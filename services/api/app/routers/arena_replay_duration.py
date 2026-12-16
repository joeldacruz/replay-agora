"""Duração do replay por quadra — App de Gestão da Arena.

Leitura: gestor e operador da PRÓPRIA arena (e global_admin com MFA). Alteração: gestor da arena ou global_admin.
Escopo sempre pela arena do contexto validado; quadra de outra arena => 404.
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy.orm import Session

from .. import replay_duration as rd
from ..db import get_db
from ..deps import ArenaCtx, ArenaGate
from ..models import Court

router = APIRouter(prefix="/api/arena/{arena_id}", tags=["arena-replay-duration"])
staff = ArenaGate("arena_admin", "arena_operator")
admin = ArenaGate("arena_admin")


class DurationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seconds: StrictInt
    expectedVersion: StrictInt | None = None


def _court(db: Session, c: ArenaCtx, court_id: str) -> Court:
    ct = db.get(Court, court_id)
    if not ct or ct.arena_id != c.arena.id:
        raise rd.err(404, "court_not_found", "Quadra não encontrada.")
    return ct


@router.get("/replay-durations")
def list_durations(c: ArenaCtx = Depends(staff), db: Session = Depends(get_db)):
    courts = db.query(Court).filter_by(arena_id=c.arena.id).order_by(Court.number).all()
    return {"canEdit": c.role in ("arena_admin", "global_admin"), "courts": [rd.describe(db, x) for x in courts]}


@router.get("/courts/{court_id}/replay-duration")
def get_duration(court_id: str, c: ArenaCtx = Depends(staff), db: Session = Depends(get_db)):
    return rd.describe(db, _court(db, c, court_id))


@router.put("/courts/{court_id}/replay-duration")
def set_duration(court_id: str, body: DurationIn, c: ArenaCtx = Depends(admin), db: Session = Depends(get_db)):
    ct = _court(db, c, court_id)
    out = rd.request_change(db, ct, body.seconds, c.user.id, body.expectedVersion)
    db.commit()
    return out
