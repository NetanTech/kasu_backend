"""Turn one typed sentence into a draft transaction (PRD §7.4). Nothing is stored here.

    "sold 5 bags rice 45k to Mama Ngozi" -> sale of 5 bags of rice, 45,000 naira, to Mama Ngozi

English only (decision D9). Rule-based, so every field has a plain reason for its value. Each
field carries a confidence and the text it came from. Fields below `FLAG_BELOW`, and required
fields that are missing, are reported so the user checks them. A draft is never committed here:
the caller posts `transaction_payload()` to POST /transactions once the user confirms.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum
from typing import Any

from app.models.enums import Settlement, TransactionKind
from app.services.classification import guess_category, guess_kind
from app.services.normalization import parse_amount, parse_date
from app.services.units import UNIT_WORDS, split_product_phrase

FLAG_BELOW = 0.7

PRODUCT_KINDS = frozenset({TransactionKind.SALE, TransactionKind.PURCHASE})

# The word that introduces the counterparty, and the role it plays: "to X" buys, "from X" sells.
_COUNTERPARTY = {
    TransactionKind.SALE: ("to", "customer"),
    TransactionKind.PURCHASE: ("from", "supplier"),
}

# Words that carry the sentence's structure, not its content. Removed before the rest is read
# as a product or a description.
_STOP = frozenset(
    {
        "sold", "sell", "sale", "sales", "bought", "buy", "purchased", "got", "paid", "pay",
        "received", "to", "from", "for", "on", "at", "of", "the", "a", "an", "and", "with",
        "today", "yesterday", "cash", "credit", "naira", "ngn", "owes", "owed", "owing", "unpaid",
        "debt", "later", "pending", "owner", "took", "my", "some",
    }
)  # fmt: skip

# A counterparty name is 1-4 words, and stops before any word that connects it to the rest.
_NAME_BREAK = (
    "on|at|for|cash|credit|today|yesterday|paid|owes|owing|unpaid|naira|ngn|to|from|and|with"
)
_NAME_WORD = rf"(?!(?:{_NAME_BREAK})\b)[a-z][a-z'.\-]*"
_NAME = rf"{_NAME_WORD}(?:\s+{_NAME_WORD}){{0,3}}"
_NAME_ENDS = rf"(?=\s+(?:{_NAME_BREAK})\b|\s+[\d₦#]|\s*$)"
_AMOUNT = re.compile(r"^(?P<cur>[₦#]|n(?=\d))?(?P<num>\d[\d,]*(?:\.\d+)?)(?P<mult>[km])?$", re.I)
_DATE = re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})\b")
_CREDIT = re.compile(r"\b(?:on credit|credit|owes?|owing|owed|unpaid|debt|later|pending)\b", re.I)
_PAID = re.compile(r"\b(?:paid|cash|transfer|pos)\b", re.I)


@dataclass(frozen=True)
class FieldGuess:
    value: Any
    confidence: float
    source: str | None = None  # the text the value came from, when there is one


FIELDS = (
    "kind",
    "occurred_on",
    "amount",
    "settlement",
    "quantity",
    "unit",
    "product_name",
    "counterparty_name",
    "counterparty_kind",
    "category",
    "description",
)

_PAYLOAD_KEYS = (
    "kind",
    "occurred_on",
    "amount",
    "settlement",
    "quantity",
    "unit",
    "product_name",
    "counterparty_name",
    "category",
    "description",
)


@dataclass
class TextDraft:
    text: str
    fields: dict[str, FieldGuess]

    @property
    def missing(self) -> list[str]:
        required = ["kind", "amount"]
        if self.fields["kind"].value in PRODUCT_KINDS:
            required.append("product_name")
        return [name for name in required if self.fields[name].value is None]

    @property
    def flagged(self) -> list[str]:
        """Fields to check before confirming: low confidence, or required and missing."""
        missing = self.missing
        return [
            name
            for name, field in self.fields.items()
            if (field.value is not None and field.confidence < FLAG_BELOW) or name in missing
        ]

    def transaction_payload(self) -> dict[str, str]:
        """What POST /transactions takes if the user confirms this draft as it stands."""
        return {
            key: _as_text(self.fields[key].value)
            for key in _PAYLOAD_KEYS
            if self.fields[key].value is not None
        }


def _as_text(value: Any) -> str:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _without(tokens: list[str], indexes: set[int]) -> list[str]:
    return [token for i, token in enumerate(tokens) if i not in indexes]


def parse_sentence(text: str, today: date) -> TextDraft:
    original = " ".join(text.split())
    lower = original.lower()
    fields: dict[str, FieldGuess] = {}

    # Classify the words, not the numbers: "paid 5000 for diesel" must read as "paid for diesel".
    wordy = " ".join(t for t in lower.split() if not any(c.isdigit() for c in t))
    kind_guess = guess_kind(wordy)
    kind = kind_guess.value
    fields["kind"] = FieldGuess(kind, kind_guess.confidence if kind else 0.0)

    # The counterparty comes first: its name would otherwise be read as product or description.
    rest = original
    fields["counterparty_name"] = FieldGuess(None, 0.0)
    fields["counterparty_kind"] = FieldGuess(None, 0.0)
    if kind in _COUNTERPARTY:
        preposition, role = _COUNTERPARTY[kind]
        match = re.search(rf"\b{preposition}\s+({_NAME}){_NAME_ENDS}", original, re.I)
        if match:
            fields["counterparty_name"] = FieldGuess(match.group(1).strip(), 0.85, match.group(0))
            fields["counterparty_kind"] = FieldGuess(role, 0.85)
            rest = original[: match.start()] + " " + original[match.end() :]

    # Date: an explicit date, "today" or "yesterday". Without one, today is an assumption.
    occurred_on = FieldGuess(today, 0.75, "no date given, so today")
    relative = re.search(r"\b(yesterday|today)\b", rest, re.I)
    explicit = _DATE.search(rest)
    if relative:
        word = relative.group(1).lower()
        day = today - timedelta(days=1) if word == "yesterday" else today
        occurred_on = FieldGuess(day, 0.9, word)
        rest = rest[: relative.start()] + " " + rest[relative.end() :]
    elif explicit and (parsed := parse_date(explicit.group(0))).value is not None:
        occurred_on = FieldGuess(parsed.value, 0.9, explicit.group(0))
        rest = rest[: explicit.start()] + " " + rest[explicit.end() :]
    fields["occurred_on"] = occurred_on

    # Settlement: credit if the sentence says so, else paid (an assumption, so lower confidence).
    credit = _CREDIT.search(rest)
    paid = _PAID.search(rest)
    if credit:
        fields["settlement"] = FieldGuess(Settlement.CREDIT, 0.85, credit.group(0))
    elif paid:
        fields["settlement"] = FieldGuess(Settlement.PAID, 0.85, paid.group(0))
    else:
        fields["settlement"] = FieldGuess(Settlement.PAID, 0.75, "no settlement given, so paid")

    # Amount: a number with a naira sign, a "k" or "m", or followed by the word naira is money.
    # A bare number followed by a unit ("5 bags") is a quantity, not money.
    tokens = [t for t in (raw.strip(".,;:!?") for raw in rest.split()) if t]
    candidates: list[tuple[int, Any, bool]] = []  # (token index, amount, explicitly marked)
    for index, token in enumerate(tokens):
        match = _AMOUNT.match(token)
        if not match:
            continue
        following = tokens[index + 1].lower() if index + 1 < len(tokens) else ""
        if following in UNIT_WORDS:
            continue
        parsed = parse_amount(token)
        if parsed.value is None:
            continue
        marked = bool(match.group("cur") or match.group("mult") or following in ("naira", "ngn"))
        candidates.append((index, parsed.value, marked))

    chosen: tuple[int, Any, bool] | None = None
    if candidates:
        marked_pool = [c for c in candidates if c[2]]
        pool = marked_pool or candidates
        chosen = max(pool, key=lambda c: c[1])
        # Several numbers and no sign on any of them: we took the largest, so it's a guess.
        confidence = (
            (0.95 if chosen[2] else 0.85) if len(pool) == 1 else (0.6 if chosen[2] else 0.5)
        )
        fields["amount"] = FieldGuess(chosen[1], confidence, tokens[chosen[0]])
    else:
        fields["amount"] = FieldGuess(None, 0.0)

    used = {chosen[0]} if chosen else set()
    # A bare number left over next to a chosen amount is most likely a quantity ("sold 3 45000").
    leftover = [c for c in candidates if c is not chosen and not c[2]]
    quantity_guess = None
    if kind in PRODUCT_KINDS and leftover:
        quantity_guess = (leftover[0][1], tokens[leftover[0][0]])
        used.add(leftover[0][0])

    words = [t for t in _without(tokens, used) if t.lower() not in _STOP]
    phrase = " ".join(words)

    if kind in PRODUCT_KINDS:
        product = split_product_phrase(phrase) if phrase else None
        name = product.name if product and product.name else None
        if name is None:
            fields["product_name"] = FieldGuess(None, 0.0)
        else:
            has_letters = bool(re.search(r"[a-z]", name, re.I))
            fields["product_name"] = FieldGuess(name, 0.8 if has_letters else 0.3, phrase)
        if product and product.quantity is not None:
            fields["quantity"] = FieldGuess(product.quantity, 0.9, phrase)
            fields["unit"] = FieldGuess(product.unit, 0.9 if product.unit else 0.0, phrase)
        elif quantity_guess is not None:
            fields["quantity"] = FieldGuess(quantity_guess[0], 0.6, quantity_guess[1])
            fields["unit"] = FieldGuess(None, 0.0)
        else:
            fields["quantity"] = FieldGuess(None, 0.0)
            fields["unit"] = FieldGuess(None, 0.0)
        fields["description"] = FieldGuess(None, 0.0)
        fields["category"] = FieldGuess(None, 0.0)
    else:
        # Expenses, withdrawals, payments: the rest of the sentence describes what it was for.
        fields["product_name"] = FieldGuess(None, 0.0)
        fields["quantity"] = FieldGuess(None, 0.0)
        fields["unit"] = FieldGuess(None, 0.0)
        fields["description"] = FieldGuess(phrase or None, 0.7 if phrase else 0.0, phrase or None)
        category = guess_category(wordy)
        fields["category"] = FieldGuess(category.value, category.confidence)

    return TextDraft(text=original, fields={name: fields[name] for name in FIELDS})
