# Supported platforms and versions

What Firstchair `0.1.0a3` and the work on `main` support, and the evidence
behind each line. **Verified** means a real run on that version passed.
**Tested** means the synthetic test suite passed there. **Accepted** means
Firstchair runs it, but nobody has recorded a real run on it yet.

## Operating systems

| Platform | Status | Evidence |
| --- | --- | --- |
| Linux | Supported | CI on Ubuntu 24.04 with every Python version below. Real provider runs on Fedora 43 (x86-64), 2026-12-01 |
| macOS | Supported, tested | CI on `macos-latest` with Python 3.12. No real provider run has been recorded on macOS |
| Windows | Not supported | Not tested. Several features need POSIX, listed below |

These features need POSIX (Linux or macOS). On other systems they stop
with a clear error or report less, never guess:

| Feature | Without POSIX |
| --- | --- |
| Reading usage from Claude Code, Grok, Copilot and Antigravity `/usage` screens | Needs a pseudo-terminal. Grok, Copilot and Antigravity report no reading. Claude Code falls back to a tiny prompt that spends a little usage |
| `conduct resume`, and telling a live conductor from a dead one | Needs file locks. Resume is refused and liveness reads `unknown` |
| `firstchair resume` and `recover` of a saved run | Refused: run recovery needs file locks |
| Stopping a worker's whole process tree on timeout or cancel | Only the worker process itself is stopped |
| The account ledger lock | Not taken, so two Firstchair processes writing it at once may lose an update |

## Python

| Version | Status |
| --- | --- |
| 3.12 | Tested on Linux and macOS. Real provider runs on Linux |
| 3.13 | Tested on Linux |
| 3.14 | Tested on Linux |
| 3.11 and older | Not supported (`requires-python >= 3.12`) |

The console (`fchair`) needs the `tui` extra, which installs Textual 8.2.8
or a later 8.x.

## Provider CLIs

Firstchair checks each CLI's `--version` before it starts a stage. A version
outside the accepted range, or a prerelease, is refused with
`unsupported_provider_version`.

| Provider | Verified | Accepted range |
| --- | --- | --- |
| Codex CLI | 0.170.0, 0.171.0, 0.172.0 | 0.170.0 up to, not including, 0.180.0 |
| Claude Code | 2.1.328, 2.1.329, 2.1.333, 2.1.334 | 2.1.328 up to, not including, 2.2.0 |
| Grok Build | 1.0.77 | 1.0.77 up to, not including, 1.1.0 |
| GitHub Copilot CLI | 1.0.117 | 1.0.117 up to, not including, 1.1.0 |
| Antigravity CLI | 1.5.20, 1.5.21 | 1.5.20 up to, not including, 1.6.0 |
| claude-swap (optional) | 1.2.0 | 1.2.0 up to, not including, 1.3.0 |

On 2026-12-01 each latest verified version passed these real runs on Linux
with Python 3.12:

- a `firstchair run` plan, review and answer (Codex with a Claude Code
  reviewer, and Antigravity alone; Grok Build and Copilot were verified the
  same way earlier);
- a five-part read score led by each of the five, with `--limit 4` and
  account rotation: 25 parts, all completed with measured usage;
- a write part from each of the five in one score, each passing its own
  test check;
- a limit-2 score with a cancel and a resume that skipped the completed
  part;
- a usage reading for every account with no prompt sent.

What each provider can and cannot report is in the
[README](../README.md#what-each-assistant-can-do). The exact commands are in
[provider contracts](provider-contracts.md).

## Keeping this current

When a provider releases a version, `firstchair doctor` shows it as
`compatible` while it is in range. Add it to `VERIFIED` in
`src/firstchair/versions.py` and to this page only after the real runs
above pass on it. A version outside the range needs its output checked
against the parsers first, then a new range.
