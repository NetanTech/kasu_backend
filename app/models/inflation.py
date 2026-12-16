"""Official consumer price index figures, one row per series and month (PRD §13).

This is platform reference data, not a business's data: it has no `business_id` and no row-level
security. Figures are loaded by an operator (`python -m app.jobs.cpi load`) after the statistics
office publishes them. A series is one index with one base, so its figures are only compared with
each other, never with another series.
"""

from datetime import date
from decimal import Decimal

from sqlalchemy import Date, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import CreatedAt, UUIDPk


class CpiObservation(UUIDPk, CreatedAt, Base):
    __tablename__ = "cpi_observations"
    __table_args__ = (UniqueConstraint("series", "month", name="uq_cpi_series_month"),)

    series: Mapped[str] = mapped_column(String(60))
    month: Mapped[date] = mapped_column(Date)  # always the first day of the month
    index_value: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    # Where the figure came from: the publication and table it was copied from.
    source: Mapped[str] = mapped_column(String(200))
