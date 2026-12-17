"""Registra `arena_open_hours` no Alembic SEM alterar instalações existentes.

A tabela já existe em produção (criada manualmente, sem migração). Esta revisão é IDEMPOTENTE:
  * tabela ausente  -> cria (instalação limpa);
  * tabela presente -> NÃO a recria nem apaga dados; apenas garante as colunas usadas pelo código (adiciona as que faltarem, nulas).
Downgrade é deliberadamente um no-op: não há como saber se a tabela veio desta migração ou da instalação anterior, e apagá-la perderia dados.

Revision ID: 0018
Revises: 0017
"""
from alembic import op
import sqlalchemy as sa

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

COLUMNS = {"schedule_json": sa.Text(), "version": sa.Integer(), "search_step_minutes": sa.Integer(), "court_search_json": sa.Text(), "updated_at": sa.String(40)}


def upgrade():
    insp = sa.inspect(op.get_bind())
    if not insp.has_table("arena_open_hours"):
        op.create_table("arena_open_hours",
                        sa.Column("arena_id", sa.String(32), sa.ForeignKey("arenas.id", ondelete="CASCADE"), primary_key=True),
                        sa.Column("schedule_json", sa.Text(), nullable=False),
                        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
                        sa.Column("search_step_minutes", sa.Integer(), nullable=False, server_default="60"),
                        sa.Column("court_search_json", sa.Text(), nullable=True),
                        sa.Column("updated_at", sa.String(40), nullable=True))
        return
    have = {c["name"] for c in insp.get_columns("arena_open_hours")}
    for name, typ in COLUMNS.items():
        if name not in have:                                   # instalação antiga sem a coluna: acrescenta (aditivo, nula)
            op.add_column("arena_open_hours", sa.Column(name, typ, nullable=True))


def downgrade():
    pass
