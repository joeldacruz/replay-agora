"""Vídeo de teste PRIVADO com captura REAL (segmentos do buffer da quadra), gerado pelo AGENTE com o mesmo processamento dos replays reais.

Fluxo: Portal DEV pede (AgentTask `ad_test_clip`) → o agente (CLI isolado) monta o MP4 a partir de cópias dos segmentos COMPLETOS do buffer →
envia a esta API → o Portal reproduz/baixa com autenticação e o arquivo EXPIRA em 24 h.
Garantias: sem ReplayEvent/Video/fila de publicação/galeria dos jogadores; nada em buffer/motores é tocado; só `global_admin`; auditado."""
import hashlib
import json
import re
import secrets
import tempfile
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from .. import ad_rules, ad_service as svc, audit, framing, mediainfo, personalization_rules as pr, storage
from ..db import get_db, utcnow
from ..deps import Auth, platform_auth
from ..models import AgentTask, Court, CourtSetting
from ..ratelimit import RateLimiter
from .agent import bound
from .agent_remote import _server
from .personalization import read_schedule

router = APIRouter(prefix="/api/platform", tags=["portal-real-test-clip"])
agent_router = APIRouter(prefix="/api/agent/v1/remote", tags=["agent-real-test-clip"])
KIND = "ad_test_clip"
TTL_S = 24 * 3600
ORDER_TTL = timedelta(minutes=10)
MAX_CLIP_BYTES = 80 * 1024 * 1024
HEX32 = re.compile(r"^[0-9a-f]{32}\Z")
heavy = RateLimiter(10, 60)


class RealTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    courtId: str = Field(min_length=8, max_length=40)
    frameId: str | None = Field(None, min_length=8, max_length=40)
    day: str | None = None


def _frame_path(arena_id: str, task_id: str) -> Path:
    return storage.path_for(storage.make_key(arena_id, "adtests", f"frame-{task_id}.png"))


def _purge(arena_id: str) -> None:
    import time
    d = storage.path_for(storage.make_key(arena_id, "adtests", "x.mp4")).parent
    if not d.is_dir():
        return
    now = time.time()
    for old in list(d.glob("*.mp4")) + list(d.glob("frame-*.png")):
        try:
            if now - old.stat().st_mtime > TTL_S:
                old.unlink()
        except OSError:
            pass


def _view(t: AgentTask, arena_id: str) -> dict:
    res = json.loads(t.result_json) if t.result_json else {}
    expired = t.status in ("pending", "delivered") and t.expires_at < utcnow()
    status = "expired" if expired else t.status
    out = {"taskId": t.id, "status": status, "error": t.error, "createdAt": t.created_at.isoformat() + "Z", "private": True}
    p = json.loads(t.params_json)
    out |= {"courtId": p.get("courtId"), "seconds": p.get("seconds"), "frameId": p.get("frameId")}
    rid = res.get("renderId")
    if status == "done" and rid and HEX32.match(rid):
        base = f"/api/platform/arenas/{arena_id}/personalization/test-renders/{rid}"
        until = (t.finished_at or t.created_at) + timedelta(seconds=TTL_S)
        if until < utcnow():
            out["status"] = "expired"
        else:
            out |= {"renderId": rid, "url": base, "downloadUrl": base + "?download=1", "expiresAt": until.isoformat() + "Z", "segments": res.get("segments"),
                    "duration": res.get("duration"), "bytes": res.get("bytes")}
    return out


@router.post("/arenas/{arena_id}/personalization/real-test", status_code=201)
def create(arena_id: str, body: RealTestIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    heavy.check(a.user.id)
    svc.arena_or_404(db, arena_id)
    court = svc.courts_of_arena(db, arena_id, [body.courtId])[0]
    srv = svc_server(db, court)
    if not court.local_court_key:
        raise svc.err(409, "court_not_linked", "A quadra não tem chave local; vincule-a ao servidor da arena.")
    if db.query(AgentTask).filter(AgentTask.server_id == srv.id, AgentTask.kind == KIND, AgentTask.status.in_(("pending", "delivered")),
                                  AgentTask.expires_at > utcnow()).first():
        raise svc.err(409, "test_in_progress", "Já existe um teste com captura real em andamento neste servidor. Aguarde terminar.")
    today = ad_rules.today_sp()
    try:
        day = ad_rules.parse_day(body.day) if body.day else today
    except ValueError as exc:
        raise svc.err(422, "invalid_date", str(exc)) from None
    fid = body.frameId
    if not fid:
        data, _, _ = read_schedule(court)
        fid = pr.effective_frame(data, day)[0] if data else None
    if not fid:
        raise svc.err(422, "no_frame", "A quadra não tem moldura efetiva; escolha uma moldura.")
    f = svc.frame_or_404(db, fid, arena_id)
    ver = svc.current_version(db, f)
    occupied, _ = svc.occupied_slots(db, court, ver, day)
    png = svc.render(db, ver, occupied) if occupied else svc._read_png(ver.storage_key, ver.sha256)
    layout = framing.validate_layout(json.loads(ver.layout_json))
    window = framing.validate_window(json.loads(ver.window_json), ver.width, ver.height)
    cs = db.get(CourtSetting, court.id)
    seconds = max(4, min(60, round((cs.pre_s + cs.post_s) if cs else 22)))
    now = utcnow()
    t = AgentTask(arena_id=arena_id, server_id=srv.id, kind=KIND, created_by=a.user.id, created_at=now, expires_at=now + ORDER_TTL, params_json="{}")
    db.add(t)
    db.flush()
    t.params_json = json.dumps({"taskId": t.id, "courtId": court.id, "courtKey": court.local_court_key, "frameId": f.id, "seconds": seconds,
                                "frame": {"sha256": hashlib.sha256(png).hexdigest(), "bytes": len(png), "width": ver.width, "height": ver.height,
                                          "out": "1080x1920", "layout": layout, "window": window}, "occupiedSlots": sorted(o["slot"] for o in occupied)})
    _purge(arena_id)
    fp = _frame_path(arena_id, t.id)
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(png)
    audit.record(db, a.user.id, arena_id, "platform.personalization_real_test_requested", "court", court.id, {"taskId": t.id, "frameId": f.id, "seconds": seconds})
    db.commit()
    return _view(t, arena_id)


def svc_server(db: Session, court: Court):
    from ..trigger_interval import server_of
    srv = server_of(db, court)
    if not srv:
        raise svc.err(409, "court_not_linked", "Esta quadra ainda não está vinculada a um servidor local ativo.")
    return srv


@router.get("/arenas/{arena_id}/personalization/real-tests/{task_id}")
def status(arena_id: str, task_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    svc.arena_or_404(db, arena_id)
    t = db.get(AgentTask, task_id) if HEX32.match(task_id) else None
    if not t or t.kind != KIND or t.arena_id != arena_id:
        raise svc.err(404, "not_found", "Teste não encontrado.")
    return _view(t, arena_id)


# ------------------------------------------------------------------------------------------------ agente
def _task(db: Session, ag, task_id: str) -> tuple[AgentTask, dict]:
    s = _server(db, ag)
    t = db.get(AgentTask, task_id)
    if not t or t.server_id != s.id or t.kind != KIND or t.arena_id != s.arena_id:
        raise HTTPException(404, {"code": "not_found", "message": "tarefa não encontrada"})
    if t.status != "delivered" or t.expires_at < utcnow():
        raise HTTPException(409, {"code": "not_active", "message": "tarefa não está ativa"})
    return t, json.loads(t.params_json)


@agent_router.get("/test-clips/{task_id}/frame")
def agent_frame(task_id: str, ag=Depends(bound), db: Session = Depends(get_db)):
    t, p = _task(db, ag, task_id)
    fp = _frame_path(t.arena_id, t.id)
    if not fp.is_file():
        raise HTTPException(404, {"code": "gone", "message": "moldura do teste expirada"})
    return Response(fp.read_bytes(), media_type="image/png", headers={"Cache-Control": "no-store"})


@agent_router.post("/test-clips/{task_id}")
async def agent_upload(task_id: str, request: Request, ag=Depends(bound), db: Session = Depends(get_db)):
    t, p = _task(db, ag, task_id)
    declared = request.headers.get("content-length")
    if declared is None or not declared.isdigit() or int(declared) > MAX_CLIP_BYTES or int(declared) < 1024:
        raise HTTPException(413, {"code": "bad_size", "message": "tamanho do arquivo inválido"})
    chunks, total = [], 0
    async for ch in request.stream():
        total += len(ch)
        if total > MAX_CLIP_BYTES:
            raise HTTPException(413, {"code": "too_large", "message": "arquivo grande demais"})
        chunks.append(ch)
    data = b"".join(chunks)
    want = request.headers.get("x-clip-sha256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", want) or hashlib.sha256(data).hexdigest() != want:
        raise HTTPException(422, {"code": "sha_mismatch", "message": "SHA-256 do arquivo diverge do informado"})
    with tempfile.TemporaryDirectory(dir=storage.root()) as tmp:
        part = Path(tmp) / "clip.mp4"
        part.write_bytes(data)
        try:
            info = mediainfo.video_info(part)
        except Exception:
            raise HTTPException(422, {"code": "invalid_media", "message": "arquivo não é um MP4 válido"}) from None
        if (info.width, info.height) != (1080, 1920) or info.video_codec != "h264" or not 2 <= info.duration <= 90:
            raise HTTPException(422, {"code": "invalid_media", "message": "o teste precisa ser 1080×1920 H.264 de até 90 s"})
        token = secrets.token_hex(16)
        key = storage.make_key(t.arena_id, "adtests", f"{token}.mp4")
        storage.ensure_parent(key)
        part.replace(storage.path_for(key))
    t.status, t.finished_at, t.error = "done", utcnow(), None
    t.result_json = json.dumps({"renderId": token, "bytes": len(data), "duration": round(info.duration, 2), "segments": request.headers.get("x-clip-segments", "")[:20]})
    try:
        _frame_path(t.arena_id, t.id).unlink()
    except OSError:
        pass
    audit.record(db, None, t.arena_id, "agent.personalization_real_test_uploaded", "court", p.get("courtId"), {"taskId": t.id, "bytes": len(data)})
    db.commit()
    return {"ok": True}
