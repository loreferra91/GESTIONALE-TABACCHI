"""Commercial date for new operations only; never reinterpret legacy timestamps."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
ROME = ZoneInfo('Europe/Rome')

def business_day(instant=None):
    value = instant or datetime.now(timezone.utc)
    if value.tzinfo is None:
        raise ValueError('An aware technical timestamp is required')
    return value.astimezone(ROME).date()
