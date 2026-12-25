"""freeform shadow arm

virtual_trades.arm gains SHADOW_FREEFORM: open-ended exploratory analyst proposals (roadmap 13.8), running
with require_setup=False and analyst_open_v1.j2 across both candidate and NO_SETUP bars in shadow only.
SQLite stores the allowed values in a CHECK constraint, so it is rebuilt.

Revision ID: a4c7e9b2d1f6
Revises: f2c8a5e1b7d4
Create Date: 2026-12-25

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a4c7e9b2d1f6"
down_revision: str | Sequence[str] | None = "f2c8a5e1b7d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BEFORE = ("BLOCKED", "SHADOW_BASELINE", "SHADOW_ANALYST", "SHADOW_COMMITTEE", "SHADOW_CHALLENGER")
AFTER = (*BEFORE, "SHADOW_FREEFORM")


def _arm(values: tuple[str, ...]) -> sa.Enum:
    return sa.Enum(*values, name="virtualarm", native_enum=False, create_constraint=True, length=24)


def _rebuild(old: tuple[str, ...], new: tuple[str, ...]) -> None:
    with op.batch_alter_table("virtual_trades", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_virtual_trades_virtualarm"), type_="check")
        batch_op.alter_column("arm", existing_type=_arm(old), type_=_arm(new), existing_nullable=False)


def upgrade() -> None:
    """Upgrade schema."""
    _rebuild(BEFORE, AFTER)


def downgrade() -> None:
    """Downgrade schema (fails if SHADOW_FREEFORM rows exist: delete them first)."""
    _rebuild(AFTER, BEFORE)
