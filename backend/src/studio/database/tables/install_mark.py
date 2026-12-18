from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow


class InstallMark(Base):
    """Something this installation did once and must not do again, such as creating the sample.

    The rows it created can be deleted, so their absence cannot tell whether it already ran.
    """

    __tablename__ = "install_marks"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)
