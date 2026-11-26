"""add crn to scheduled sessions and unscheduled lessons

Revision ID: 0005_session_crn
Revises: 0004_nullable_instructor
Create Date: 2026-09-10

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005_session_crn"
down_revision: Union[str, None] = "0004_nullable_instructor"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("scheduled_sessions", sa.Column("crn", sa.String(length=32), nullable=True))
    op.add_column("unscheduled_lessons", sa.Column("crn", sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column("unscheduled_lessons", "crn")
    op.drop_column("scheduled_sessions", "crn")
