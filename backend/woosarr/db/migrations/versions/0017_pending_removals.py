"""pending removals: "Remove libraries" applied by the sync in the background

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-07 12:00:00.000000
"""

from alembic import op
import sqlalchemy as sa
import woosarr.db.models


revision = '0017'
down_revision = '0016'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('pending_removals',
    sa.Column('plex_user_id', sa.String(length=64), nullable=False),
    sa.Column('library_id', sa.String(length=32), nullable=False),
    sa.Column('requested_by', sa.String(length=100), nullable=False),
    sa.Column('requested_at', woosarr.db.models.UTCDateTime(), nullable=False),
    sa.Column('last_error', sa.String(length=500), nullable=True),
    sa.ForeignKeyConstraint(['library_id'], ['libraries.library_id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['plex_user_id'], ['plex_users.plex_user_id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('plex_user_id', 'library_id')
    )


def downgrade() -> None:
    op.drop_table('pending_removals')
