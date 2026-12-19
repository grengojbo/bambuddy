"""Filament calibration: start a test print, take its result, suggest a value."""

# Set by the user's own action; the queue has no say in them any more.
_RESULT_STATUSES = frozenset({"saved", "saved_not_selected", "discarded"})

_STATUS_BY_QUEUE = {
    "pending": "queued",
    "printing": "printing",
    "running": "printing",
    "completed": "printed",
    "failed": "failed",
    "cancelled": "cancelled",
    "skipped": "cancelled",
}


def effective_status(stored: str, queue_status: str | None) -> str:
    """The status to show: the result once there is one, else what the queue says.

    ``queue_status`` None is a job no longer in the queue. A print already seen
    finished stays printed then; anything else never printed.
    """
    if stored in _RESULT_STATUSES:
        return stored
    if queue_status is None:
        return stored if stored in ("printed", "failed") else "cancelled"
    return _STATUS_BY_QUEUE.get(queue_status, stored)
