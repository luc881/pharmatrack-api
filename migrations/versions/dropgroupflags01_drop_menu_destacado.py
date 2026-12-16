"""Quita show_in_nav y feature_home de animal_groups: «Visible» decide todo

Revision ID: dropgroupflags01
Revises: supticket01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "dropgroupflags01"
down_revision: Union[str, Sequence[str], None] = "supticket01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_column("animal_groups", "show_in_nav")
    op.drop_column("animal_groups", "feature_home")


def downgrade() -> None:
    op.add_column("animal_groups", sa.Column("feature_home", sa.Boolean(),
                  nullable=False, server_default="0"))
    op.add_column("animal_groups", sa.Column("show_in_nav", sa.Boolean(),
                  nullable=False, server_default="1"))
