"""Canonical units and pack sizes (PRD §9).

Every product has one canonical unit (its base unit, e.g. kg for rice). Quantities are stored in
that unit, so purchases and sales of the same product add up and cost together. Other units
convert to the base unit in one of two ways:

* standard units (g, kg, ml, l, piece, dozen) convert automatically;
* pack units (bag, sack, carton...) need a size someone has given, e.g. "1 bag = 50 kg".

When a conversion isn't known we don't guess: the entry is refused with a question instead.
"""

import re
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.models import Product, ProductUnit, Transaction
from app.services.normalization import normalize_key

# Spellings people write -> canonical unit.
_SPELLINGS: dict[str, tuple[str, ...]] = {
    "kg": ("kg", "kgs", "kilo", "kilos", "kilogram", "kilograms"),
    "g": ("g", "gm", "gms", "gram", "grams"),
    "ml": ("ml", "millilitre", "millilitres", "milliliter", "milliliters"),
    "l": ("l", "lt", "lts", "ltr", "ltrs", "litre", "litres", "liter", "liters"),
    "piece": ("piece", "pieces", "pc", "pcs"),
    "dozen": ("dozen", "dozens"),
    "bag": ("bag", "bags"),
    "sack": ("sack", "sacks"),
    "carton": ("carton", "cartons"),
    "tin": ("tin", "tins"),
    "crate": ("crate", "crates"),
    "bottle": ("bottle", "bottles"),
    "pack": ("pack", "packs", "packet", "packets"),
}
UNIT_WORDS: dict[str, str] = {word: unit for unit, words in _SPELLINGS.items() for word in words}

# Standard units convert to each other: (dimension, size in the dimension's smallest unit).
_STANDARD: dict[str, tuple[str, Decimal]] = {
    "g": ("mass", Decimal(1)),
    "kg": ("mass", Decimal(1000)),
    "ml": ("volume", Decimal(1)),
    "l": ("volume", Decimal(1000)),
    "piece": ("count", Decimal(1)),
    "dozen": ("count", Decimal(12)),
}

_NUMBER_WORDS: dict[str, Decimal] = {
    "a": Decimal(1),
    "an": Decimal(1),
    "half": Decimal("0.5"),
    "one": Decimal(1),
    "two": Decimal(2),
    "three": Decimal(3),
    "four": Decimal(4),
    "five": Decimal(5),
    "six": Decimal(6),
    "seven": Decimal(7),
    "eight": Decimal(8),
    "nine": Decimal(9),
    "ten": Decimal(10),
}
# Longest first, so "an" is tried before "a".
_QTY = r"\d+(?:\.\d+)?|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True))
_LEADING = re.compile(rf"^(?P<qty>{_QTY})\s*(?P<unit>[a-z]+)\s+(?:of\s+)?(?P<name>.+)$", re.I)
_TRAILING = re.compile(rf"^(?P<name>.+?)\s+(?P<qty>{_QTY})\s*(?P<unit>[a-z]+)$", re.I)


@dataclass(frozen=True)
class ProductPhrase:
    name: str  # the product's own name, without quantity or pack words
    quantity: Decimal | None  # from the phrase: 50 in "50kg rice"
    unit: str | None  # canonical unit from the phrase: "kg" in "50kg rice"


def canonical_unit(text: str | None) -> str | None:
    """'Bags' -> 'bag', 'KGS' -> 'kg'. Unknown units keep their normalized spelling."""
    if text is None:
        return None
    key = normalize_key(text)
    if not key:
        return None
    return UNIT_WORDS.get(key, key.replace(" ", "_")[:50])


def _quantity(text: str) -> Decimal:
    if text[0].isdigit():
        return Decimal(text)
    return _NUMBER_WORDS[text.lower()]


def split_product_phrase(text: str) -> ProductPhrase:
    """'50kg rice' and 'one bag rice' -> rice, with the quantity and unit they name.

    Only a known unit word counts, so names such as '2 in 1 soap' are left alone."""
    stripped = " ".join(text.split())
    for pattern in (_LEADING, _TRAILING):
        match = pattern.match(stripped)
        if not match:
            continue
        unit = UNIT_WORDS.get(match["unit"].lower())
        if unit is None:
            continue
        quantity = _quantity(match["qty"])
        return ProductPhrase(
            name=match["name"].strip(),
            quantity=quantity if quantity > 0 else None,
            unit=unit,
        )
    return ProductPhrase(name=stripped, quantity=None, unit=None)


def custom_factors(db: Session, product_id: uuid.UUID) -> dict[str, Decimal]:
    """Pack sizes defined for a product: unit -> how many base units one of it is."""
    rows = db.scalars(select(ProductUnit).where(ProductUnit.product_id == product_id))
    return {row.unit: Decimal(row.factor) for row in rows}


def has_quantities(db: Session, product_id: uuid.UUID) -> bool:
    return db.scalar(
        select(
            exists().where(Transaction.product_id == product_id, Transaction.quantity.is_not(None))
        )
    )


class UnitIssue(Exception):
    """The entry's unit can't be converted to the product's base unit without a pack size."""

    def __init__(self, unit: str, base: str):
        self.unit = unit
        self.base = base
        super().__init__(f"How many {base} are in one {unit}?")


def factor_to_base(unit: str, base: str, custom: dict[str, Decimal]) -> Decimal | None:
    """How many base units one `unit` is, or None if we don't know."""
    if unit == base:
        return Decimal(1)
    if unit in custom:
        return custom[unit]
    if unit in _STANDARD and base in _STANDARD and _STANDARD[unit][0] == _STANDARD[base][0]:
        return _STANDARD[unit][1] / _STANDARD[base][1]
    return None


def to_base(quantity: Decimal, unit: str, base: str, custom: dict[str, Decimal]) -> Decimal:
    factor = factor_to_base(unit, base, custom)
    if factor is None:
        raise UnitIssue(unit, base)
    return (quantity * factor).quantize(Decimal("0.0001"))


class UnitDefinitionError(Exception):
    pass


def define_unit(
    base: str, unit: str, size: Decimal, size_unit: str, custom: dict[str, Decimal]
) -> tuple[str, Decimal]:
    """Read '1 {unit} = {size} {size_unit}' and return (the unit to store, how many base units
    it is). Storing is always against the base unit, so each definition is a single factor."""
    if unit == size_unit:
        raise UnitDefinitionError("A unit can't be defined in terms of itself")
    if size_unit == base:
        return unit, size
    if unit == base:
        # 1 bag (the base) = 50 kg, so 1 kg = 1/50 bag.
        return size_unit, Decimal(1) / size
    other = factor_to_base(size_unit, base, custom)
    if other is None:
        raise UnitDefinitionError(f"How many {base} are in one {size_unit}? Define that first.")
    return unit, size * other


@dataclass(frozen=True)
class Entry:
    quantity: Decimal | None  # in the product's base unit: what is stored and analysed
    unit: str | None  # the base unit
    entered_quantity: Decimal | None  # as the user typed it
    entered_unit: str | None


def canonical_entry(
    db: Session, product: Product | None, quantity: Decimal | None, unit: str | None
) -> Entry:
    """Express an entry in the product's base unit. Raises UnitIssue if that needs a pack size."""
    if quantity is not None:
        quantity = quantity.quantize(Decimal("0.0001"))  # the column's precision
    if product is None or quantity is None:
        return Entry(quantity, unit, None, None)
    if product.unit is None and unit is not None:
        # The first unit recorded for a product becomes its canonical unit.
        product.unit = unit
    base = product.unit
    if base is None or unit is None:
        return Entry(quantity, base, quantity, unit)
    return Entry(
        to_base(quantity, unit, base, custom_factors(db, product.id)),
        base,
        quantity,
        unit,
    )
