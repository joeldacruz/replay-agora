"""Publicidade por camada sobre a moldura (tabelas ad_*), mapa de espaços, modelos, molduras derivadas e recibos de sincronização.

ADITIVA: nenhuma tabela existente é alterada. As tabelas legadas `sponsors`/`sponsor_campaigns` permanecem intactas.

Revision ID: 0017
Revises: 0016
"""
from alembic import op
import sqlalchemy as sa

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("ad_arena_state",
                    sa.Column("arena_id", sa.String(32), sa.ForeignKey("arenas.id", ondelete="CASCADE"), primary_key=True),
                    sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
                    sa.Column("updated_at", sa.DateTime(), nullable=False))
    op.create_table("ad_sponsors",
                    sa.Column("id", sa.String(32), primary_key=True),
                    sa.Column("arena_id", sa.String(32), sa.ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False),
                    sa.Column("name", sa.String(120), nullable=False),
                    sa.Column("status", sa.String(12), nullable=False, server_default="active"),
                    sa.Column("notes", sa.String(500), nullable=False, server_default=""),
                    sa.Column("created_at", sa.DateTime(), nullable=False),
                    sa.Column("updated_at", sa.DateTime(), nullable=False),
                    sa.Column("created_by", sa.String(32), nullable=True),
                    sa.Column("deleted_at", sa.DateTime(), nullable=True))
    op.create_index("ix_ad_sponsors_arena_id", "ad_sponsors", ["arena_id"])
    op.create_table("ad_sponsor_assets",
                    sa.Column("id", sa.String(32), primary_key=True),
                    sa.Column("sponsor_id", sa.String(32), sa.ForeignKey("ad_sponsors.id", ondelete="CASCADE"), nullable=False),
                    sa.Column("arena_id", sa.String(32), nullable=False),
                    sa.Column("storage_key", sa.String(300), nullable=False),
                    sa.Column("sha256", sa.String(64), nullable=False),
                    sa.Column("mime_type", sa.String(20), nullable=False),
                    sa.Column("bytes", sa.Integer(), nullable=False),
                    sa.Column("width", sa.Integer(), nullable=False),
                    sa.Column("height", sa.Integer(), nullable=False),
                    sa.Column("norm_storage_key", sa.String(300), nullable=False),
                    sa.Column("norm_sha256", sa.String(64), nullable=False),
                    sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
                    sa.Column("created_at", sa.DateTime(), nullable=False),
                    sa.Column("created_by", sa.String(32), nullable=True),
                    sa.UniqueConstraint("sponsor_id", "version"))
    op.create_index("ix_ad_sponsor_assets_sponsor_id", "ad_sponsor_assets", ["sponsor_id"])
    op.create_index("ix_ad_sponsor_assets_arena_id", "ad_sponsor_assets", ["arena_id"])
    op.create_table("ad_campaigns",
                    sa.Column("id", sa.String(32), primary_key=True),
                    sa.Column("arena_id", sa.String(32), sa.ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False),
                    sa.Column("sponsor_id", sa.String(32), sa.ForeignKey("ad_sponsors.id", ondelete="CASCADE"), nullable=False),
                    sa.Column("sponsor_asset_id", sa.String(32), sa.ForeignKey("ad_sponsor_assets.id", ondelete="RESTRICT"), nullable=False),
                    sa.Column("slot_number", sa.Integer(), nullable=False),
                    sa.Column("start_date", sa.Date(), nullable=False),
                    sa.Column("end_date", sa.Date(), nullable=True),
                    sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
                    sa.Column("draft", sa.Boolean(), nullable=False, server_default=sa.false()),
                    sa.Column("placement_json", sa.Text(), nullable=False, server_default="{}"),
                    sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
                    sa.Column("notes", sa.String(500), nullable=False, server_default=""),
                    sa.Column("created_at", sa.DateTime(), nullable=False),
                    sa.Column("updated_at", sa.DateTime(), nullable=False),
                    sa.Column("created_by", sa.String(32), nullable=True))
    op.create_index("ix_ad_campaigns_arena_id", "ad_campaigns", ["arena_id"])
    op.create_index("ix_ad_campaigns_sponsor_id", "ad_campaigns", ["sponsor_id"])
    op.create_index("ix_ad_campaign_arena_slot", "ad_campaigns", ["arena_id", "slot_number"])
    op.create_table("ad_campaign_courts",
                    sa.Column("campaign_id", sa.String(32), sa.ForeignKey("ad_campaigns.id", ondelete="CASCADE"), primary_key=True),
                    sa.Column("court_id", sa.String(32), sa.ForeignKey("courts.id", ondelete="CASCADE"), primary_key=True))
    op.create_index("ix_ad_campaign_courts_court_id", "ad_campaign_courts", ["court_id"])
    op.create_table("frame_ad_slots",
                    sa.Column("id", sa.String(32), primary_key=True),
                    sa.Column("frame_version_id", sa.String(32), sa.ForeignKey("frame_versions.id", ondelete="CASCADE"), nullable=False),
                    sa.Column("slot_number", sa.Integer(), nullable=False),
                    sa.Column("geometry_json", sa.Text(), nullable=False),
                    sa.Column("appearance_json", sa.Text(), nullable=False),
                    sa.Column("created_at", sa.DateTime(), nullable=False),
                    sa.Column("updated_at", sa.DateTime(), nullable=False),
                    sa.UniqueConstraint("frame_version_id", "slot_number"))
    op.create_index("ix_frame_ad_slots_frame_version_id", "frame_ad_slots", ["frame_version_id"])
    op.create_table("ad_slot_templates",
                    sa.Column("id", sa.String(32), primary_key=True),
                    sa.Column("arena_id", sa.String(32), sa.ForeignKey("arenas.id", ondelete="CASCADE"), nullable=False),
                    sa.Column("name", sa.String(80), nullable=False),
                    sa.Column("ref_width", sa.Integer(), nullable=False),
                    sa.Column("ref_height", sa.Integer(), nullable=False),
                    sa.Column("slots_json", sa.Text(), nullable=False),
                    sa.Column("created_at", sa.DateTime(), nullable=False),
                    sa.Column("created_by", sa.String(32), nullable=True),
                    sa.UniqueConstraint("arena_id", "name"))
    op.create_index("ix_ad_slot_templates_arena_id", "ad_slot_templates", ["arena_id"])
    op.create_table("ad_derived_frames",
                    sa.Column("id", sa.String(32), primary_key=True),
                    sa.Column("arena_id", sa.String(32), nullable=False),
                    sa.Column("frame_version_id", sa.String(32), nullable=False),
                    sa.Column("cache_key", sa.String(64), nullable=False, unique=True),
                    sa.Column("storage_key", sa.String(300), nullable=False),
                    sa.Column("sha256", sa.String(64), nullable=False),
                    sa.Column("bytes", sa.Integer(), nullable=False),
                    sa.Column("width", sa.Integer(), nullable=False),
                    sa.Column("height", sa.Integer(), nullable=False),
                    sa.Column("compositor_version", sa.Integer(), nullable=False),
                    sa.Column("inputs_json", sa.Text(), nullable=False, server_default="{}"),
                    sa.Column("created_at", sa.DateTime(), nullable=False))
    op.create_index("ix_ad_derived_frames_arena_id", "ad_derived_frames", ["arena_id"])
    op.create_index("ix_ad_derived_frames_frame_version_id", "ad_derived_frames", ["frame_version_id"])
    op.create_table("ad_court_sync",
                    sa.Column("court_id", sa.String(32), sa.ForeignKey("courts.id", ondelete="CASCADE"), primary_key=True),
                    sa.Column("arena_id", sa.String(32), nullable=False),
                    sa.Column("last_fetch_at", sa.DateTime(), nullable=True),
                    sa.Column("sync_requested_at", sa.DateTime(), nullable=True),
                    sa.Column("receipt_revision", sa.String(64), nullable=True),
                    sa.Column("receipt_frame_sha256", sa.String(64), nullable=True),
                    sa.Column("receipt_version_id", sa.String(32), nullable=True),
                    sa.Column("receipt_at", sa.DateTime(), nullable=True),
                    sa.Column("receipt_agent_id", sa.String(32), nullable=True),
                    sa.Column("receipt_error", sa.String(300), nullable=True),
                    sa.Column("receipt_ok", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index("ix_ad_court_sync_arena_id", "ad_court_sync", ["arena_id"])


def downgrade():
    for t in ("ad_court_sync", "ad_derived_frames", "ad_slot_templates", "frame_ad_slots", "ad_campaign_courts", "ad_campaigns",
              "ad_sponsor_assets", "ad_sponsors", "ad_arena_state"):
        op.drop_table(t)
