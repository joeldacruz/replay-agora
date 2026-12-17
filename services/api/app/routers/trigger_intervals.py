"""Intervalo mínimo entre acionamentos da botoeira (por quadra): Portal DEV + contrato do agente. Independe da duração do replay."""
import json

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy.orm import Session

from .. import audit, remote_config as rc, trigger_interval as ti
from ..db import get_db, utcnow
from ..deps import Auth, platform_auth
from ..models import Court, CourtTriggerInterval, LocalServer, ServerEvent
from ..ratelimit import RateLimiter
from .agent import bound
from .agent_remote import _server

router = APIRouter(prefix="/api/platform", tags=["portal-trigger-interval"])
agent_router = APIRouter(prefix="/api/agent/v1/remote", tags=["agent-trigger-interval"])
writes = RateLimiter(60, 60)


class IntervalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seconds: StrictInt
    expectedVersion: StrictInt | None = None


def _court(db: Session, court_id: str) -> Court:
    c = db.get(Court, court_id)
    if not c:
        raise ti.err(404, "court_not_found", "Quadra não encontrada.")
    return c


@router.get("/arenas/{arena_id}/trigger-intervals")
def list_intervals(arena_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    from .. import ad_service as svc
    svc.arena_or_404(db, arena_id)
    return [ti.describe(db, c) for c in svc.courts_of_arena(db, arena_id) if c.status != "inactive"]


@router.put("/courts/{court_id}/trigger-interval")
def set_interval(court_id: str, body: IntervalIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    writes.check(a.user.id)
    out = ti.request_change(db, _court(db, court_id), body.seconds, a.user.id, body.expectedVersion)
    db.commit()
    return out


# ------------------------------------------------------------------------------------------------ agente
@agent_router.get("/trigger-interval")
def pending_orders(dryRun: bool = False, ag=Depends(bound), db: Session = Depends(get_db)):
    """Pedidos ainda não confirmados DESTE servidor (reentregues até a confirmação). Sem comandos, caminhos ou segredos."""
    s = _server(db, ag)
    rows = (db.query(CourtTriggerInterval, Court).join(Court, Court.id == CourtTriggerInterval.court_id)
            .filter(CourtTriggerInterval.server_id == s.id, Court.arena_id == s.arena_id, CourtTriggerInterval.state.in_(("pending", "delivered"))).order_by(Court.number).all())
    items, now = [], utcnow()
    for row, court in rows:
        cur = ti.server_of(db, court)
        if row.requested_s is None or not ti.valid(row.requested_s) or not cur or cur.id != s.id:
            continue
        if row.state == "pending" and not dryRun:
            row.state, row.delivered_at = "delivered", now
        items.append({"courtKey": court.local_court_key, "version": row.version, "seconds": row.requested_s})
    db.commit()
    return Response(json.dumps({"serverId": s.id, "arenaId": s.arena_id, "items": items}), media_type="application/json", headers={"Cache-Control": "no-store"})


class ResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt = Field(ge=1)
    requestedS: StrictInt
    ok: bool
    observedS: StrictInt | None = None
    error: str | None = Field(None, max_length=300)


@agent_router.post("/trigger-interval/{court_key}/result")
def order_result(court_key: str, body: ResultIn, ag=Depends(bound), db: Session = Depends(get_db)):
    """'applied' só com ok=true E valor lido de volta == pedido, na versão corrente. Versão antiga => 409; repetição => idempotente."""
    s = _server(db, ag)
    court = db.query(Court).filter_by(arena_id=s.arena_id, local_court_key=court_key).first()
    row = db.get(CourtTriggerInterval, court.id) if court else None
    cur = ti.server_of(db, court) if court else None
    if not row or row.requested_s is None or row.server_id != s.id or not cur or cur.id != s.id:
        raise HTTPException(404, {"code": "not_found", "message": "pedido não encontrado para este servidor"})
    if body.version != row.version:
        raise HTTPException(409, {"code": "stale_version", "message": "versão substituída por pedido mais novo; resultado ignorado", "currentVersion": row.version})
    if body.requestedS != row.requested_s:
        raise HTTPException(422, {"code": "mismatch", "message": "valor informado difere do pedido desta versão"})
    if row.state in ("applied", "failed"):
        return {"ok": True, "status": row.state, "duplicate": True}
    now = utcnow()
    if body.ok:
        if body.observedS != row.requested_s or not ti.valid(body.observedS):
            raise HTTPException(422, {"code": "unconfirmed", "message": "aplicação só é aceita com o valor lido de volta igual ao pedido"})
        row.state, row.applied_s, row.applied_version, row.applied_at, row.error = "applied", body.observedS, row.version, now, None
    else:
        row.state, row.applied_at = "failed", None
        row.applied_s = body.observedS if ti.valid(body.observedS) else None
        row.error = rc.redact(body.error or "falha ao aplicar")[:300]
    db.add(ServerEvent(server_id=s.id, arena_id=s.arena_id, kind="config_applied" if body.ok else "config_failed",
                       detail=f"intervalo {court_key} v{row.version}: {row.state}"[:300]))
    audit.record(db, None, s.arena_id, "agent.trigger_interval_" + row.state, "court", court.id, {"version": row.version, "seconds": row.requested_s, "observed": body.observedS})
    db.commit()
    return {"ok": True, "status": row.state}


class ObservedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    courtKey: str = Field(min_length=1, max_length=60)
    observedS: StrictInt


class ObservedIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[ObservedItem] = Field(max_length=8)


@agent_router.post("/trigger-interval/observed")
def observed(body: ObservedIn, ag=Depends(bound), db: Session = Depends(get_db)):
    """Leitura do arquivo de configuração do leitor (reconciliação). Não cria pedido nem confirma nada."""
    s = _server(db, ag)
    accepted, ignored = [], []
    for it in body.items:
        court = db.query(Court).filter_by(arena_id=s.arena_id, local_court_key=it.courtKey).first()
        cur = ti.server_of(db, court) if court else None
        if not court or not cur or cur.id != s.id:
            ignored.append({"courtKey": it.courtKey, "reason": "quadra não vinculada a este servidor"})
        elif not ti.valid(it.observedS):
            ignored.append({"courtKey": it.courtKey, "reason": "valor fora de 0–30"})
        else:
            ti.record_observation(db, court, s, it.observedS)
            accepted.append(it.courtKey)
    db.commit()
    return {"ok": True, "accepted": accepted, "ignored": ignored}
