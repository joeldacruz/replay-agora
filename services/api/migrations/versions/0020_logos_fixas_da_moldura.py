"""Logos fixas na arte de molduras já publicadas (tabela aditiva; não altera molduras).

Revision ID: 0020
Revises: 0019
"""
from alembic import op
import sqlalchemy as sa

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ad_frame_fixed_logos",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("arena_id", sa.String(32), nullable=False),
        sa.Column("frame_id", sa.String(32), sa.ForeignKey("frames.id", ondelete="CASCADE"), nullable=False),
        sa.Column("slot_number", sa.Integer(), nullable=False),
        sa.Column("sponsor_name", sa.String(120), nullable=False),
        sa.Column("note", sa.String(300), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("frame_id", "slot_number"),
    )
    op.create_index("ix_ad_frame_fixed_logos_arena_id", "ad_frame_fixed_logos", ["arena_id"])
    op.create_index("ix_ad_frame_fixed_logos_frame_id", "ad_frame_fixed_logos", ["frame_id"])


def downgrade():
    op.drop_index("ix_ad_frame_fixed_logos_frame_id", table_name="ad_frame_fixed_logos")
    op.drop_index("ix_ad_frame_fixed_logos_arena_id", table_name="ad_frame_fixed_logos")
    op.drop_table("ad_frame_fixed_logos")
