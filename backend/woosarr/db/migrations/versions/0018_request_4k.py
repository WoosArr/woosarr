"""media requests: 4K requests (Seerr's 4K Radarr/Sonarr)

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-23 12:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = '0018'
down_revision = '0017'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('media_requests') as batch_op:
        batch_op.add_column(sa.Column('is4k', sa.Boolean(), nullable=False, server_default='0'))


def downgrade() -> None:
    with op.batch_alter_table('media_requests') as batch_op:
        batch_op.drop_column('is4k')
