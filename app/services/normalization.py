"""Turning messy human input into canonical values (PRD §9).

Rule of thumb: when something can't be resolved reliably, return an *issue* rather than guess.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

from dateutil import parser as date_parser

_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]")

# "#" is widely typed for ₦ on keyboards without the naira sign.
_CURRENCY_MARKERS = re.compile(r"(₦|#|ngn|naira|n(?=\d))", re.IGNORECASE)
_MULTIPLIERS = {"k": Decimal(1_000), "m": Decimal(1_000_000)}

_YEAR_FIRST = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:$|[ T])")

# Excel stores dates as days since 1899-12-30 (with the 1900 leap-year bug baked in).
_EXCEL_EPOCH = date(1899, 12, 30)


def normalize_key(text: str) -> str:
    """Comparison key for names: lowercase, no punctuation, single spaces."""
    text = _PUNCT.sub(" ", text.lower())
    return _WS.sub(" ", text).strip()


# Words merchants actually write for how a sale happened, mapped to one canonical channel.
_CHANNEL_ALIASES = {
    "walk in": "walk_in",
    "in store": "walk_in",
    "instore": "walk_in",
    "shop": "walk_in",
    "store": "walk_in",
    "counter": "walk_in",
    "wa": "whatsapp",
    "whats app": "whatsapp",
    "whatsapp": "whatsapp",
    "ig": "instagram",
    "insta": "instagram",
    "instagram": "instagram",
    "telephone": "phone",
    "call": "phone",
    "website": "online",
    "web": "online",
    "online": "online",
    "dispatch": "delivery",
    "delivery": "delivery",
}


def normalize_channel(text: str | None) -> str | None:
    """'Walk-in' or 'in store' -> walk_in. Unlisted channels keep their normalized name."""
    if text is None:
        return None
    key = normalize_key(text)
    if not key:
        return None
    return _CHANNEL_ALIASES.get(key, key.replace(" ", "_"))[:100]


def normalize_location(text: str | None) -> str | None:
    """Trim and collapse spaces. Spelling is kept as typed; analytics groups case-insensitively."""
    if text is None:
        return None
    return _WS.sub(" ", text).strip()[:100] or None


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, normalize_key(a), normalize_key(b)).ratio()


@dataclass(frozen=True)
class Parsed[T]:
    value: T | None
    issue: str | None = None


def to_minor(amount: Decimal) -> int:
    """₦ 1,234.56 -> 123456 kobo."""
    return int((amount * 100).quantize(Decimal(1)))


def from_minor(minor: int) -> Decimal:
    return (Decimal(minor) / 100).quantize(Decimal("0.01"))


def parse_amount(raw: object) -> Parsed[Decimal]:
    """Parse amounts like 5000, "₦5,000", "5k", "(2,500)", "NGN 1.2m".

    Returns the absolute value; sign is carried by the transaction kind, not the amount.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return Parsed(None)
    if isinstance(raw, bool):
        return Parsed(None, f"'{raw}' is not an amount")
    if isinstance(raw, int | float | Decimal):
        try:
            value = abs(Decimal(str(raw)))
        except InvalidOperation:
            return Parsed(None, f"'{raw}' is not an amount")
        return Parsed(value.quantize(Decimal("0.01")))

    text = str(raw).strip().lower()
    text = _CURRENCY_MARKERS.sub("", text)
    # "(2,500)" is accounting-style negative; "5,000/-" is a common way to close an amount.
    text = text.replace(",", "").replace(" ", "").strip("()-+/")
    multiplier = Decimal(1)
    if text and text[-1] in _MULTIPLIERS:
        multiplier = _MULTIPLIERS[text[-1]]
        text = text[:-1]
    try:
        value = Decimal(text) * multiplier
    except InvalidOperation:
        return Parsed(None, f"Could not read '{raw}' as an amount")
    return Parsed(abs(value).quantize(Decimal("0.01")))


_UNICODE_FRACTIONS = {"½": " 1/2", "¼": " 1/4", "¾": " 3/4", "⅓": " 1/3", "⅔": " 2/3"}
# "2 bags", "2.5kg", "1/2 bag", "1 1/2 bags" (after "1½" -> "1 1/2")
_QUANTITY = re.compile(r"^\s*(?:(\d+)\s+(\d+)/(\d+)|(\d+)/(\d+)|(\d+(?:\.\d+)?))")


def _plain(value: Decimal) -> Decimal:
    """Drop trailing zeros without switching to exponent form (10, not 1E+1)."""
    return value.quantize(Decimal(1)) if value == value.to_integral() else value.normalize()


def parse_quantity(raw: object) -> Parsed[Decimal]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return Parsed(None)
    if isinstance(raw, int | float | Decimal) and not isinstance(raw, bool):
        return Parsed(Decimal(str(raw)))
    text = str(raw)
    for symbol, fraction in _UNICODE_FRACTIONS.items():
        text = text.replace(symbol, fraction)
    match = _QUANTITY.match(text)
    if not match:
        return Parsed(None, f"Could not read '{raw}' as a quantity")
    whole, num, den, f_num, f_den, plain = match.groups()
    if plain is not None:
        return Parsed(Decimal(plain))
    num, den = (num, den) if whole is not None else (f_num, f_den)
    if int(den) == 0:
        return Parsed(None, f"Could not read '{raw}' as a quantity")
    fraction = (Decimal(num) / Decimal(den)).quantize(Decimal("0.0001"))
    return Parsed(_plain(Decimal(whole or 0) + fraction))


def parse_date(raw: object) -> Parsed[date]:
    """Parse dates, assuming day-first (Nigerian convention: 03/04/2026 = 3 April)."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return Parsed(None)
    if isinstance(raw, datetime):
        return Parsed(raw.date())
    if isinstance(raw, date):
        return Parsed(raw)
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        # Excel serial date (plausible range: 1990..2100)
        if 32874 <= raw <= 73051:
            return Parsed(_EXCEL_EPOCH + timedelta(days=int(raw)))
        return Parsed(None, f"'{raw}' is not a date")
    text = str(raw).strip()
    # Year first (2026-11-04, 2026/11/04, 2026.11.04) is always year-month-day; dayfirst
    # would wrongly read 2026/11/04 as 11 April.
    year_first = _YEAR_FIRST.match(text)
    if year_first:
        try:
            return Parsed(date(*(int(g) for g in year_first.groups())))
        except ValueError:
            return Parsed(None, f"Could not read '{raw}' as a date")
    try:
        return Parsed(date_parser.parse(text, dayfirst=True).date())
    except (ValueError, OverflowError):
        return Parsed(None, f"Could not read '{raw}' as a date")
