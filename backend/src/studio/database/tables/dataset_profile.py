from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base


class DatasetProfile(Base):
    """Description and pinned version that the Datasets screen attaches to one dataset name.
    The harbor registry supplies the list; `DatasetPublication` decides publication per version."""

    __tablename__ = "dataset_profiles"

    # Registry entry name. All versions share one row.
    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    # When empty, the screen shows the registry name.
    title: Mapped[str] = mapped_column(String(200), default="")
    # When empty, the screen shows the description from registry.json.
    description: Mapped[str] = mapped_column(String(2000), default="")
    recommended_use: Mapped[str] = mapped_column(String(2000), default="")
    # Note shown in the admin table.
    note: Mapped[str] = mapped_column(String(2000), default="")
    # Version listed for Hub and custom datasets. When empty, the latest version is listed.
    pinned_version: Mapped[str | None] = mapped_column(String(200), default=None)


class DatasetPublication(Base):
    """One published (dataset name, version). Versions without a row are unpublished."""

    __tablename__ = "dataset_publications"

    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    version: Mapped[str] = mapped_column(String(200), primary_key=True)
    # Admin email and time of publication. Empty for rows filled when this table was created.
    published_by: Mapped[str | None] = mapped_column(String(320), default=None)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
