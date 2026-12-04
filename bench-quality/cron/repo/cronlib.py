from datetime import datetime


def next_run(expr: str, after: datetime) -> datetime | None:
    """Return the first run of a cron expression strictly after ``after``. See SPEC.md."""
    raise NotImplementedError
