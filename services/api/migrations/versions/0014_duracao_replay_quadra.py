"""Sincronização da duração do replay por quadra (aditiva).

Revision ID: 0014
Revises: 0013
"""
from alembic import op
import sqlalchemy as sa

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "court_replay_durations",
        sa.Column("court_id", sa.String(32), sa.ForeignKey("courts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("arena_id", sa.String(32), nullable=False),
        sa.Column("server_id", sa.String(32), sa.ForeignKey("local_servers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("requested_s", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("requested_by", sa.String(32), nullable=True),
        sa.Column("requested_at", sa.DateTime(), nullable=False),
        sa.Column("delivered_at", sa.DateTime(), nullable=True),
        sa.Column("applied_s", sa.Integer(), nullable=True),
        sa.Column("applied_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("applied_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.String(300), nullable=True),
    )
    op.create_index("ix_court_replay_durations_arena_id", "court_replay_durations", ["arena_id"])
    op.create_index("ix_court_replay_durations_server_id", "court_replay_durations", ["server_id"])


def downgrade():
    op.drop_index("ix_court_replay_durations_server_id", table_name="court_replay_durations")
    op.drop_index("ix_court_replay_durations_arena_id", table_name="court_replay_durations")
    op.drop_table("court_replay_durations")
