"""Duração do replay legado desacoplada de court_settings.pre_s: observação do motor e pedido opcional.

Aditiva em dados: nenhuma linha existente é apagada ou reescrita (apenas colunas novas e NOT NULL relaxado).

Revision ID: 0015
Revises: 0014
"""
from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("court_replay_durations") as b:
        b.add_column(sa.Column("observed_s", sa.Integer(), nullable=True))
        b.add_column(sa.Column("observed_at", sa.DateTime(), nullable=True))
        b.alter_column("requested_s", existing_type=sa.Integer(), nullable=True)


def downgrade():
    # linhas só de observação (sem pedido) não existem na 0014: removê-las é a única perda, e é só leitura do motor.
    op.execute("DELETE FROM court_replay_durations WHERE requested_s IS NULL")
    with op.batch_alter_table("court_replay_durations") as b:
        b.alter_column("requested_s", existing_type=sa.Integer(), nullable=False)
        b.drop_column("observed_at")
        b.drop_column("observed_s")
