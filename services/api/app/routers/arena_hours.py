"""Expediente semanal e granularidade opcional de busca do jogador (sem bloquear replays)."""
import json
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit
from ..db import get_db
from ..deps import Auth, platform_auth, user_auth
from ..models import Arena, Court, Membership

router = APIRouter(tags=["arena-open-hours"])
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
HHMM = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


def minute(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


class Period(BaseModel):
    opens: str
    closes: str

    @model_validator(mode="after")
    def validate_period(self):
        if not HHMM.fullmatch(self.opens) or not HHMM.fullmatch(self.closes):
            raise ValueError("Horário inválido; use HH:MM entre 00:00 e 23:59")
        return self


class DayHours(Period):
    enabled: bool
    breaks: list[Period] = Field(default_factory=list, max_length=1)

    @model_validator(mode="after")
    def validate_breaks(self):
        if not self.enabled and self.breaks:
            raise ValueError("Um dia fechado não pode conter segundo período")
        if self.enabled and self.breaks:
            first_end = minute(self.closes)
            first_start = minute(self.opens)
            if first_end <= first_start:
                first_end += 1440
            second = self.breaks[0]
            second_start = minute(second.opens)
            # O segundo periodo precisa ser depois do primeiro, no mesmo dia de inicio.
            if first_end > 1440 or second_start < first_end:
                raise ValueError("O segundo período deve começar depois do primeiro, sem sobreposição")
        return self


class HoursUpdate(BaseModel):
    expectedVersion: int = Field(0, ge=0)
    searchStepMinutes: int = Field(60)  # Compatibilidade com configuracoes anteriores
    courtSearchSteps: dict[str, int] = Field(default_factory=dict, max_length=100)
    days: dict[str, DayHours]

    @model_validator(mode="after")
    def validate_week(self):
        if set(self.days) != set(DAYS):
            raise ValueError("Informe os sete dias da semana")
        if self.searchStepMinutes not in (15, 30, 60):
            raise ValueError("Intervalo legado de busca deve ser 15, 30 ou 60 minutos")
        if any(step not in (15, 30, 60) for step in self.courtSearchSteps.values()):
            raise ValueError("Cada quadra deve usar 15, 30 ou 60 minutos")
        return self


def _lookup(db, arena_id):
    return db.execute(text("SELECT schedule_json, version, search_step_minutes, court_search_json FROM arena_open_hours WHERE arena_id=:id"), {"id": arena_id}).mappings().first()


def _out(ar, row):
    return {"arenaId": ar.id, "timezone": ar.timezone, "configured": row is not None,
            "days": json.loads(row["schedule_json"]) if row else {},
            "searchStepMinutes": int(row["search_step_minutes"]) if row else 60,
            "courtSearchSteps": json.loads(row["court_search_json"]) if row and row["court_search_json"] else {},
            "version": int(row["version"]) if row else 0}


@router.get("/api/platform/arenas/{arena_id}/open-hours")
def platform_get_hours(arena_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    ar = db.get(Arena, arena_id)
    if ar is None:
        raise HTTPException(404, "arena não encontrada")
    return _out(ar, _lookup(db, arena_id))


@router.put("/api/platform/arenas/{arena_id}/open-hours")
def platform_put_hours(arena_id: str, body: HoursUpdate, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    ar = db.get(Arena, arena_id)
    if ar is None:
        raise HTTPException(404, "arena não encontrada")
    known = {c.id for c in db.query(Court).filter(Court.arena_id == arena_id, Court.status != "inactive").all()}
    if set(body.courtSearchSteps) != known:
        raise HTTPException(422, "Informe um intervalo para cada quadra ativa; atualize a pagina")
    old = _lookup(db, arena_id)
    current = int(old["version"]) if old else 0
    if body.expectedVersion != current:
        raise HTTPException(409, "Horários alterados em outra sessão; atualize antes de salvar")
    data = {key: body.days[key].model_dump() for key in DAYS}
    serialized = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    court_json = json.dumps(body.courtSearchSteps, sort_keys=True, separators=(",", ":"))
    stamp = datetime.now(timezone.utc).isoformat()
    try:
        if old:
            result = db.execute(text("""UPDATE arena_open_hours SET schedule_json=:s,search_step_minutes=:step,court_search_json=:court_json,
                                       version=version+1,updated_at=:ts WHERE arena_id=:id AND version=:v"""),
                                {"s": serialized, "step": body.searchStepMinutes, "court_json": court_json, "ts": stamp, "id": arena_id, "v": current})
            if result.rowcount != 1:
                db.rollback()
                raise HTTPException(409, "Expediente alterado simultaneamente")
        else:
            db.execute(text("""INSERT INTO arena_open_hours (arena_id,schedule_json,search_step_minutes,court_search_json,version,updated_at)
                               VALUES (:id,:s,:step,:court_json,1,:ts)"""),
                       {"id": arena_id, "s": serialized, "step": body.searchStepMinutes, "court_json": court_json, "ts": stamp})
        audit.record(db, a.user.id, ar.id, "platform.arena_open_hours_update", "arena", ar.id,
                     {"days": data, "searchStepMinutes": body.searchStepMinutes, "courtSearchSteps": body.courtSearchSteps, "version": current + 1})
        db.commit()
    except HTTPException:
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Expediente atualizado em outra sessão")
    return _out(ar, _lookup(db, arena_id))


@router.get("/api/arenas/{arena_id}/open-hours")
def user_get_hours(arena_id: str, a: Auth = Depends(user_auth), db: Session = Depends(get_db)):
    ar = db.get(Arena, arena_id)
    membership = db.query(Membership.id).filter(Membership.arena_id == arena_id,
        Membership.user_id == a.user.id, Membership.status == "active").first()
    if not ar or ar.status != "active" or membership is None:
        raise HTTPException(404, "arena não encontrada")
    return _out(ar, _lookup(db, arena_id))
