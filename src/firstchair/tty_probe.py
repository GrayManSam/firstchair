"""Ask an interactive CLI one slash command in a private pseudo-terminal.

Some provider CLIs show account usage only inside their interactive session
(Grok Build's and Claude Code's ``/usage``). This module starts the CLI in a
pseudo-terminal in an empty temporary folder, answers the queries a real
terminal would (cursor position, terminal identity, colors), waits until the
session takes input, types the command, collects what it draws, and stops
the whole process group. It sends no prompt to a model.

POSIX only: callers check ``os.name`` first.
"""

from __future__ import annotations

import os
import re
import select
import signal
import tempfile
import time
from collections.abc import Callable, Sequence

from . import consent

READ_LIMIT = 2 * 1024 * 1024
ROWS, COLUMNS = 40, 120

# Control sequences. Cursor moves become a space so words drawn cell by cell stay apart.
_MOVE = re.compile(r"\x1b\[[0-9;]*[HfGd]")
_ANSI = re.compile(
    r"\x1b\[[0-9;?<>=!]*[ -/]*[@-~]"          # CSI
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"     # OSC
    r"|\x1bP[^\x1b]*\x1b\\"                   # DCS
    r"|\x1b[=>()78NOM][0-9A-Za-z]?"           # short escapes
)

# Terminal queries a TUI may wait on, and what an xterm-like terminal answers.
_ANSWERS: tuple[tuple[re.Pattern[bytes], Callable[[re.Match[bytes]], bytes]], ...] = (
    (re.compile(rb"\x1b\[6n"), lambda m: b"\x1b[1;1R"),
    (re.compile(rb"\x1b\[\?6n"), lambda m: b"\x1b[?1;1R"),
    (re.compile(rb"\x1b\[>0?q"), lambda m: b"\x1bP>|xterm(390)\x1b\\"),
    (re.compile(rb"\x1b\[>0?c"), lambda m: b"\x1b[>41;390;0c"),
    (re.compile(rb"\x1b\[0?c"), lambda m: b"\x1b[?62;22c"),
    (re.compile(rb"\x1b\[\?u"), lambda m: b"\x1b[?0u"),
    (re.compile(rb"\x1b\[18t"), lambda m: b"\x1b[8;%d;%dt" % (ROWS, COLUMNS)),
    (re.compile(rb"\x1b\[14t"), lambda m: b"\x1b[4;800;1200t"),
    (re.compile(rb"\x1b\[16t"), lambda m: b"\x1b[6;20;10t"),
    (re.compile(rb"\x1b\[\?(\d+)\$p"), lambda m: b"\x1b[?" + m.group(1) + b";2$y"),
    (re.compile(rb"\x1b\](1[01]);\?(?:\x07|\x1b\\)"),
     lambda m: b"\x1b]" + m.group(1) + b";rgb:1414/1414/1414\x1b\\"),
)


def screen_text(raw: bytes) -> str:
    """What a terminal shows, roughly: control sequences removed, cursor moves as spaces."""
    text = raw.decode("utf-8", errors="replace")
    return _ANSI.sub("", _MOVE.sub(" ", text))


def answer_queries(chunk: bytes) -> bytes:
    """The replies a terminal would send for the queries in ``chunk``, in order."""
    found: list[tuple[int, bytes]] = []
    for pattern, reply in _ANSWERS:
        found.extend((match.start(), reply(match)) for match in pattern.finditer(chunk))
    return b"".join(reply for _, reply in sorted(found))


class ProbeError(Exception):
    """The CLI never took input or never drew the answer."""


class ConsentRequired(ProbeError):
    """The CLI stopped to ask the person something (consent.py). The probe never answers it."""


class RateLimitSwitch(ProbeError):
    """Copilot asked "Switch to Copilot Fusion mode?" after a rate limit. The probe never answers it."""


def ask(
    argv: Sequence[str],
    env: dict[str, str],
    command: str,
    *,
    ready: Callable[[str], bool],
    answered: Callable[[str], bool],
    timeout: float = 45.0,
    quiet: float = 1.5,
    after: Callable[[str], None] | None = None,
    cwd: str | None = None,
    respond: Sequence[tuple[str, Sequence[bytes]]] = (),
) -> str:
    """Run ``argv`` in a pseudo-terminal, type ``command``, and return the screen text after it.

    ``ready(screen)`` says the session takes input; it must also have been
    quiet for ``quiet`` seconds, since a starting session redraws often.
    ``answered(screen_after_command)`` says the answer has been drawn.
    ``after(folder)`` runs once the CLI has stopped, with the folder it ran in,
    so the caller can remove what the CLI filed under that folder.
    ``cwd`` runs the CLI in that folder instead of a fresh temporary one.
    ``respond`` lists (text, keystrokes): when ``text`` appears on screen before
    the session is ready, the keystrokes are typed once, a moment apart (for
    example to accept a trust prompt for the probe's own folder).
    """
    import fcntl
    import pty
    import struct
    import termios

    child_env = {**env, "TERM": "xterm-256color", "COLUMNS": str(COLUMNS), "LINES": str(ROWS)}
    deadline = time.monotonic() + timeout
    output = b""
    with tempfile.TemporaryDirectory(prefix="firstchair-tty-") as temporary:
        scratch = cwd or temporary
        pid, fd = pty.fork()
        if pid == 0:  # The child: the CLI alone in an empty folder.
            try:
                os.chdir(scratch)
                os.execve(argv[0], list(argv), child_env)
            finally:
                os._exit(127)
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLUMNS, 0, 0))
            last = time.monotonic()

            def pump(done: Callable[[], bool]) -> bool:
                nonlocal output, last
                while time.monotonic() < deadline:
                    readable, _, _ = select.select([fd], [], [], 0.1)
                    if readable:
                        try:
                            chunk = os.read(fd, 65536)
                        except OSError:
                            return False  # The CLI exited.
                        if not chunk:
                            return False
                        output += chunk
                        last = time.monotonic()
                        if len(output) > READ_LIMIT:
                            raise ProbeError("too much output")
                        replies = answer_queries(chunk)
                        if replies:
                            os.write(fd, replies)
                    if done():
                        return True
                return False

            answered_prompts: set[int] = set()

            def startup_done() -> bool:
                screen = screen_text(output)
                # Copilot's "Switch to Copilot Fusion mode?" is checked before anything
                # is typed: Enter would choose Yes and move the session to other models.
                if consent.detect_switch(screen):
                    raise RateLimitSwitch(consent.detect_switch(screen) or "")
                for index, (text, keys) in enumerate(respond):
                    if index not in answered_prompts and text in screen:
                        answered_prompts.add(index)
                        for key in keys:
                            os.write(fd, key)
                            time.sleep(0.4)
                        return False
                # A consent question (consent.py) is the person's to answer: stop now
                # instead of waiting out the timeout, and never answer it.
                if consent.detect(screen):
                    raise ConsentRequired(consent.detect(screen) or "")
                return time.monotonic() - last >= quiet and ready(screen)

            started = pump(startup_done)
            if not started:
                raise ProbeError("the session never took input")
            mark = len(output)
            os.write(fd, command.encode())
            time.sleep(0.4)
            os.write(fd, b"\r")
            sent_at = time.monotonic()
            confirmed = False

            def answer_done() -> bool:
                nonlocal confirmed
                screen = screen_text(output[mark:])
                if consent.detect_switch(screen):
                    raise RateLimitSwitch(consent.detect_switch(screen) or "")
                if consent.detect(screen):
                    raise ConsentRequired(consent.detect(screen) or "")
                if answered(screen):
                    return True
                # Grok Build's slash-command completion popup treats the first Enter
                # as confirming the completion ("enter confirm"); send a second Enter to run it.
                if not confirmed and time.monotonic() - sent_at >= 0.6 and "enter confirm" in screen.lower():
                    confirmed = True
                    os.write(fd, b"\r")
                return False

            if not pump(answer_done):
                raise ProbeError("no answer to " + command)
            settle = time.monotonic() + 0.6  # The rest of the panel.
            pump(lambda: time.monotonic() > settle)
            return screen_text(output[mark:])
        finally:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(pid, sig)
                except (ProcessLookupError, PermissionError):
                    break
                time.sleep(0.2)
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
            if after is not None:
                after(scratch)
