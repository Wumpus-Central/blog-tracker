from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


MAX_RETRY_AFTER_SECONDS = 60.0


class NonRetryableError(RuntimeError):
    """Error that should abort immediately without retry attempts."""


class GuardTriggeredError(NonRetryableError):
    """Raised when an anomaly guard aborts processing to prevent bad writes/spam."""


class RateLimitError(RuntimeError):
    """Raised on HTTP 429 responses, optionally carrying a parsed Retry-After delay."""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


def parse_retry_after(value, max_seconds=MAX_RETRY_AFTER_SECONDS):
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None

    try:
        delay = float(raw)
    except ValueError:
        try:
            retry_dt = parsedate_to_datetime(raw)
            if retry_dt.tzinfo is None:
                retry_dt = retry_dt.replace(tzinfo=timezone.utc)
            delay = (retry_dt - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError):
            return None

    if delay < 0:
        return 0.0
    if max_seconds is not None:
        return min(delay, float(max_seconds))
    return delay
