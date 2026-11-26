"""allow null instructor_user_id on scheduled/unassigned rows

Revision ID: 0004_nullable_instructor
Revises: 0003_instructor_uuid
Create Date: 2026-09-10

"""

from typing import Sequence, Union

from alembic import op

revision: str = "0004_nullable_instructor"
down_revision: Union[str, None] = "0003_instructor_uuid"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column("scheduled_sessions", "instructor_user_id", nullable=True)
    op.alter_column("unscheduled_lessons", "instructor_user_id", nullable=True)


def downgrade() -> None:
    op.execute(
        """
        UPDATE scheduled_sessions
        SET instructor_user_id = '00000000-0000-0000-0000-000000000000'
        WHERE instructor_user_id IS NULL
        """
    )
    op.execute(
        """
        UPDATE unscheduled_lessons
        SET instructor_user_id = '00000000-0000-0000-0000-000000000000'
        WHERE instructor_user_id IS NULL
        """
    )
    op.alter_column("scheduled_sessions", "instructor_user_id", nullable=False)
    op.alter_column("unscheduled_lessons", "instructor_user_id", nullable=False)
