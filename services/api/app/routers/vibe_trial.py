"""Piloto isolado Arena Vibe: solicitação temporária, nunca alteração de CourtSetting.

Não altera configuração da câmera, buffer, controlador nem revisão remota.
Usa AgentTask com status 'queued' (fora da fila genérica 'pending').
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import audit, storage
from ..db import get_db, utcnow
from ..deps import Auth, platform_auth
from ..models import AgentTask, ArenaAgent, Court, CourtSetting, Frame, FrameVersion, LocalServer
from .agent import bound

platform_router = APIRouter(prefix="/api/platform", tags=["vibe-trial-portal"])
agent_router = APIRouter(prefix="/api/agent/v1/remote", tags=["vibe-trial-agent"])
KIND = "vibe_trial"
COURT_KEY = "QUADRA_02"
MAX_TRIAL_MINUTES = 10


class TrialRequest(BaseModel):
    frameId: str = Field(min_length=8, max_length=80)


class TrialResult(BaseModel):
    ok: bool
    message: str = Field(default="", max_length=240)
    video: str | None = Field(default=None, max_length=120)


def _court(db: Session, court_id: str):
    c = db.get(Court, court_id)
    if not c or c.local_court_key != COURT_KEY or c.status != "active":
        raise HTTPException(404, "Quadra 02 ativa não encontrada")
    cs = db.get(CourtSetting, c.id)
    s = db.get(LocalServer, cs.server_id) if cs and cs.server_id else None
    if not s or s.arena_id != c.arena_id or s.status != "active" or not s.agent_id:
        raise HTTPException(409, "Quadra 02 sem servidor e agente ativo vinculados")
    return c, cs, s


def _task(db: Session, task_id: str, server: LocalServer):
    t = db.get(AgentTask, task_id)
    if not t or t.kind != KIND or t.server_id != server.id or t.arena_id != server.arena_id:
        raise HTTPException(404, "ensaio não encontrado")
    return t


def _agent_server(db: Session, agent: ArenaAgent):
    s = db.query(LocalServer).filter_by(agent_id=agent.id).first()
    if not s or s.status != "active" or s.arena_id != agent.arena_id:
        raise HTTPException(404, "agente sem servidor ativo")
    court = db.query(Court).join(CourtSetting, Court.id == CourtSetting.court_id).filter(
        Court.arena_id == s.arena_id, Court.local_court_key == COURT_KEY,
        CourtSetting.server_id == s.id, Court.status == "active").first()
    if not court:
        raise HTTPException(404, "Quadra 02 não vinculada a este agente")
    return s, court


def _expire(db, server):
    now = utcnow()
    for t in db.query(AgentTask).filter(AgentTask.server_id == server.id, AgentTask.kind == KIND,
        AgentTask.status.in_(("queued", "delivered")), AgentTask.expires_at < now):
        t.status = "expired"
        t.finished_at = now
        t.error = "prazo do teste esgotado"


def _out(t):
    params = json.loads(t.params_json)
    return {"id": t.id, "status": t.status, "frameId": params.get("frameId"),
        "frameName": params.get("frameName"), "version": params.get("frameVersion"),
        "expiresAt": t.expires_at.isoformat() + "Z", "result": json.loads(t.result_json) if t.result_json else None,
        "error": t.error}


@platform_router.post("/courts/{court_id}/vibe-trials", status_code=201)
def queue_trial(court_id: str, body: TrialRequest, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    c, _, s = _court(db, court_id)
    _expire(db, s)
    conflict = db.query(AgentTask).filter(AgentTask.server_id == s.id, AgentTask.kind == KIND,
        AgentTask.status.in_(("queued", "delivered"))).first()
    if conflict:
        db.commit()
        raise HTTPException(409, "já há ensaio em andamento; aguarde sua conclusão ou expiração")
    f = db.get(Frame, body.frameId)
    if not f or f.deleted_at or not f.available or f.arena_id != c.arena_id or f.orientation != "vertical" or f.court_id not in (None, c.id):
        raise HTTPException(422, "moldura não disponível para a Quadra 02")
    v = db.get(FrameVersion, f.current_version_id)
    if not v or v.arena_id != c.arena_id or v.frame_id != f.id or (v.width, v.height) != (1080, 1920):
        raise HTTPException(422, "moldura precisa ser vertical de 1080×1920")
    if not re.fullmatch(r"[0-9a-f]{64}", v.sha256):
        raise HTTPException(422, "SHA da moldura inválido")
    from .. import framing
    try:
        framing.validate_layout(json.loads(v.layout_json))
        framing.validate_window(json.loads(v.window_json), v.width, v.height)
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        raise HTTPException(422, "composição da moldura inválida") from None
    params = {"courtId": c.id, "courtKey": COURT_KEY, "frameId": f.id,
              "frameName": f.name, "frameVersionId": v.id, "frameVersion": v.version,
              "sha256": v.sha256, "bytes": v.bytes, "width": v.width, "height": v.height,
              "out": "1080x1920"}
    t = AgentTask(arena_id=c.arena_id, server_id=s.id, kind=KIND,
        params_json=json.dumps(params), status="queued", created_by=a.user.id,
        expires_at=utcnow() + timedelta(minutes=MAX_TRIAL_MINUTES))
    db.add(t)
    db.flush()
    audit.record(db, a.user.id, c.arena_id, "platform.vibe_trial_queued", "court", c.id,
        {"frameId": f.id, "versionId": v.id, "taskId": t.id, "trialOnly": True})
    db.commit()
    return {"ok": True, **_out(t), "message": "teste solicitado; o agente da quadra precisa executar o ensaio"}


@platform_router.get("/courts/{court_id}/vibe-trials/latest")
def latest_trial(court_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    c, _, s = _court(db, court_id)
    _expire(db, s)
    t = db.query(AgentTask).filter_by(server_id=s.id, kind=KIND).order_by(AgentTask.created_at.desc()).first()
    db.commit()
    return _out(t) if t else {"status": "none", "courtKey": c.local_court_key}


@agent_router.get("/vibe-trials/{court_key}")
def pending_trial(court_key: str, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    if court_key != COURT_KEY:
        raise HTTPException(404, "quadra não autorizada")
    s, c = _agent_server(db, ag)
    _expire(db, s)
    t = db.query(AgentTask).filter(AgentTask.server_id == s.id, AgentTask.kind == KIND,
        AgentTask.status == "queued").order_by(AgentTask.created_at).first()
    db.commit()
    if not t:
        return Response(status_code=204)
    return {"id": t.id, "courtKey": c.local_court_key, "serverId": s.id,
        "arenaId": s.arena_id, "frame": json.loads(t.params_json),
        "expiresAt": t.expires_at.isoformat() + "Z"}


@agent_router.get("/vibe-trials/{task_id}/asset")
def trial_asset(task_id: str, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    s, _ = _agent_server(db, ag)
    t = _task(db, task_id, s)
    if t.status not in ("queued", "delivered") or t.expires_at < utcnow():
        raise HTTPException(409, "ensaio indisponível ou expirado")
    params = json.loads(t.params_json)
    v = db.get(FrameVersion, params["frameVersionId"])
    if not v or v.arena_id != s.arena_id or v.frame_id != params["frameId"]:
        raise HTTPException(409, "moldura não pertence à arena")
    data = storage.path_for(v.storage_key).read_bytes()
    if len(data) != v.bytes or hashlib.sha256(data).hexdigest() != v.sha256:
        raise HTTPException(409, "integridade da moldura comprometida")
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@agent_router.post("/vibe-trials/{task_id}/start")
def start_trial(task_id: str, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    s, _ = _agent_server(db, ag)
    t = _task(db, task_id, s)
    if t.status != "queued" or t.expires_at < utcnow():
        raise HTTPException(409, "ensaio já consumido ou expirado")
    t.status = "delivered"
    t.delivered_at = utcnow()
    db.commit()
    return {"ok": True}


@agent_router.post("/vibe-trials/{task_id}/result")
def finish_trial(task_id: str, body: TrialResult, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    s, _ = _agent_server(db, ag)
    t = _task(db, task_id, s)
    if t.status != "delivered":
        raise HTTPException(409, "ensaio não está em andamento")
    t.status = "done" if body.ok else "failed"
    t.finished_at = utcnow()
    t.error = None if body.ok else (body.message or "falha no ensaio")[:300]
    t.result_json = json.dumps({"ok": body.ok, "message": body.message,
        "video": body.video if body.video and re.fullmatch(r"[A-Za-z0-9._-]+\.mp4", body.video) else None})
    audit.record(db, None, s.arena_id, "agent.vibe_trial_result", "server", s.id,
        {"taskId": t.id, "ok": body.ok, "status": t.status})
    db.commit()
    return {"ok": True, "status": t.status}
