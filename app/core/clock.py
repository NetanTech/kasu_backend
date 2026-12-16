"""Calendar dates in KASU's operating timezone.

Records are stamped in UTC, but people think in local days: a sale made at 00:30 in Lagos is
today's sale even when the server clock still says yesterday in UTC, and the reverse can happen
on a server set to another zone. Every default date and every "not in the future" check uses
`local_today()`, so they all agree with each other and with the weekly briefs.

The timezone is `brief_timezone` (Africa/Lagos by default). It is one timezone for the whole
deployment; a per-business timezone would be a separate change.
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.core.config import get_settings


def local_today() -> date:
    return datetime.now(ZoneInfo(get_settings().brief_timezone)).date()
