"""Prova de vida do sincronizador de duração (coluna aditiva em local_servers).

Revision ID: 0016
Revises: 0015
"""
from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("local_servers") as b:
        b.add_column(sa.Column("duration_sync_at", sa.DateTime(), nullable=True))


def downgrade():
    with op.batch_alter_table("local_servers") as b:
        b.drop_column("duration_sync_at")
