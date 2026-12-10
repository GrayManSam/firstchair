"""Check a task's text before any run, worker or score starts."""


def check_task(task: object) -> str:
    """Return the task when it is text a provider CLI can be sent, or raise ValueError.

    A terminal can pass bytes that are not UTF-8; Python keeps them as lone
    surrogates, which cannot be written to a prompt file or a pipe. Refuse
    them here, before a run record, worktree or board exists.
    """
    if not isinstance(task, str) or not task.strip():
        raise ValueError("task must contain text")
    try:
        task.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("task must be valid UTF-8 text") from None
    return task


def read_utf8(data: bytes, where: str) -> str:
    """Decode a task file or stdin, or raise ValueError naming where it came from."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{where} is not valid UTF-8 text") from None
