"""Published marketplace listings: one immutable row per package version.

Curated phase 1: only a deployment admin publishes, so a listing is a T3
package admitted to the catalog. The manifest is stored whole (it carries no
records, secrets or connections by construction); state moves
listed -> unlisted -> revoked and never back to listed for a revoked row.
Installed copies are independent clones and are never touched by a state
change here.
"""

from uuid import UUID, uuid4

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class MarketplaceListing(Base, TimestampMixin):
    __tablename__ = "marketplace_listings"
    __table_args__ = (UniqueConstraint("package_id", "version"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    package_id: Mapped[str] = mapped_column(String(160), index=True)
    version: Mapped[str] = mapped_column(String(32))
    # listed | unlisted | revoked
    state: Mapped[str] = mapped_column(String(16), default="listed", index=True)
    publisher_organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )
    publisher_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    manifest: Mapped[dict] = mapped_column(JSONB)
    manifest_hash: Mapped[str] = mapped_column(String(64))
    state_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)

    def __repr__(self) -> str:
        return f"MarketplaceListing(package_id={self.package_id!r}, version={self.version!r})"
