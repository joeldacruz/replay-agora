"""Contrato Central <-> agente local para CONFIGURAÇÃO REMOTA (v1). O agente sempre inicia a conexão (funciona atrás de NAT).

Autenticação/assinatura/anti-replay: as mesmas do restante de /api/agent/v1 (token por agente + HMAC + nonce + epoch).
O agente só enxerga o PRÓPRIO servidor, as PRÓPRIAS revisões e arquivos da PRÓPRIA arena. A senha da câmera é entregue somente
aqui, por TLS, ao agente autenticado, junto da revisão; nunca por consulta do Portal.
"""
import base64
import json

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import audit, remote_config as rc, secretbox, storage
from ..db import get_db, utcnow
from ..models import AgentTask, ArenaAgent, Camera, ConfigRevision, FrameVersion, LocalServer, ServerEvent
from .agent import bound

router = APIRouter(prefix="/api/agent/v1/remote", tags=["agent-remote"])
MAX_RESULT = 60_000


def _server(db: Session, ag: ArenaAgent) -> LocalServer:
    s = db.query(LocalServer).filter_by(agent_id=ag.id).first()
    if not s or s.status == "revoked":
        raise HTTPException(409, "este agente não está vinculado a um servidor ativo no Portal")
    return s


def _rev(db: Session, s: LocalServer, version: int) -> ConfigRevision:
    r = db.query(ConfigRevision).filter_by(server_id=s.id, version=version).first()
    if not r:
        raise HTTPException(404, "revisão não encontrada")
    return r


def rotation_configuration(db: Session, ag: ArenaAgent, court_key: str) -> dict:
    """Consulta SOMENTE-LEITURA da orientação desejada no snapshot mais recente.

    Não consome /pending, não confirma aplicação, não expõe segredos de RTSP e
    não altera o estado de ConfigRevision. 'desired_unapplied' NÃO significa
    que o AgentService, controladores ou quadras foram configurados.
    """
    from fastapi import HTTPException
    s = _server(db, ag)
    if court_key != "QUADRA_02":
        raise HTTPException(404, "quadra fora do piloto de orientação")
    rev = rc.latest_full(db, s.id)
    if not rev or rev.status in ("falha", "revertido", "substituido"):
        raise HTTPException(409, "nenhuma configuração vigente disponível")
    snapshot = json.loads(rev.snapshot_json)
    if (snapshot.get("serverId") != s.id or snapshot.get("arenaId") != s.arena_id):
        raise HTTPException(409, "snapshot não pertence ao servidor autenticado")
    courts = [court for court in snapshot.get("courts", [])
              if isinstance(court, dict) and court.get("key") == court_key]
    if len(courts) != 1 or courts[0].get("active") is not True:
        raise HTTPException(409, "quadra ausente ou inativa")
    cam = courts[0].get("camera")
    angle = cam.get("rotationDeg") if isinstance(cam, dict) else None
    if type(angle) is not int or angle not in (0, 90, 180, 270):
        raise HTTPException(409, "orientação inválida ou ausente")
    return {
        "serverId": s.id,
        "arenaId": s.arena_id,
        "courtKey": court_key,
        "revisionId": rev.id,
        "version": rev.version,
        "revisionStatus": rev.status,
        "configurationState": ("applied" if rev.status == "aplicado" and
                               s.applied_version == rev.version else "desired_unapplied"),
        "rotationDeg": angle,
    }


@router.get("/rotation/{court_key}")
def get_rotation(court_key: str, ag: ArenaAgent = Depends(bound),
                 db: Session = Depends(get_db)):
    """Orientação sem efeito colateral; autenticada como agente do servidor."""
    return rotation_configuration(db, ag, court_key)



def current_frame_configuration(db: Session, ag: ArenaAgent, court_key: str) -> dict:
    """Consulta somente leitura das molduras selecionadas no Portal."""
    server = _server(db, ag)

    if court_key != "QUADRA_02":
        raise HTTPException(404, "quadra fora do piloto de molduras")

    snap = rc.build_snapshot(db, server)

    courts = [
        c for c in snap["courts"]
        if c["key"] == court_key and c["active"]
    ]

    if len(courts) != 1:
        raise HTTPException(404, "quadra nao vinculada ou inativa")

    court = courts[0]
    frames = court["frames"]
    formats = court["replay"]["formats"]

    selected = {}

    for orient in ("horizontal", "vertical"):
        frame = (
            frames.get(orient)
            if frames["enabled"] and orient in formats
            else None
        )

        selected[orient] = (
            {
                key: frame[key]
                for key in (
                    "frameId", "name", "versionId", "version",
                    "sha256", "bytes", "width", "height",
                    "window", "layout", "out"
                )
            }
            if frame else None
        )

    rev = rc.latest(db, server.id)

    return {
        "courtKey": court_key,
        "serverId": server.id,
        "arenaId": server.arena_id,
        "configurationState": "desired_unapplied",
        "source": "current_portal_settings",
        "latestRevisionVersion": rev.version if rev else None,
        "latestRevisionStatus": rev.status if rev else None,
        "framesEnabled": bool(frames["enabled"]),
        "formats": formats,
        "frames": selected,
    }


@router.get("/frames/{court_key}")
def get_frames(
    court_key: str,
    ag: ArenaAgent = Depends(bound),
    db: Session = Depends(get_db),
):
    """Manifesto privado de molduras, sem aplicar configuracoes."""
    return current_frame_configuration(db, ag, court_key)


from pydantic import BaseModel, ConfigDict, Field, StrictInt
from .. import replay_duration as rdur
from ..models import CourtReplayDuration, Court
from ..db import utcnow

class DurationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt = Field(ge=1)
    requestedS: StrictInt
    ok: bool
    observedS: StrictInt | None = None
    error: str | None = Field(None, max_length=300)


@router.get("/replay-duration")
def replay_duration_pending(dryRun: bool = False, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    """Pedidos de duração AINDA NÃO confirmados, só do servidor autenticado. Sem efeito sobre revisões/v4.

    Reentrega até o agente confirmar (pending|delivered): perda de resposta ou queda do agente é recuperável.
    O agente deve ignorar o que não reconhecer; esta rota nunca contém comandos, caminhos ou segredos."""
    s = _server(db, ag)
    rows = (db.query(CourtReplayDuration, Court).join(Court, Court.id == CourtReplayDuration.court_id)
            .filter(CourtReplayDuration.server_id == s.id, Court.arena_id == s.arena_id,
                    CourtReplayDuration.state.in_(("pending", "delivered"))).order_by(Court.number).all())
    items, now = [], utcnow()
    if not dryRun:                                 # simulação (--dry-run) é leitura pura: não marca entrega nem prova de vida
        s.duration_sync_at = now                   # prova de vida do sincronizador de duração (independe do heartbeat do AgentService)
    for row, court in rows:
        cur = rdur.court_server(db, court)           # o vínculo ATUAL (Portal Dev) manda: quadra movida de servidor não recebe ordem antiga
        if row.requested_s is None or not rdur.valid_seconds(row.requested_s) or not cur or cur.id != s.id:
            continue
        if row.state == "pending" and not dryRun:
            row.state, row.delivered_at = "delivered", now
        items.append({"courtKey": court.local_court_key, "version": row.version, "seconds": row.requested_s})
    db.commit()
    return Response(json.dumps({"serverId": s.id, "arenaId": s.arena_id, "items": items}), media_type="application/json",
                    headers={"Cache-Control": "no-store"})


class ObservedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    courtKey: str = Field(min_length=1, max_length=60)
    observedS: StrictInt


class ObservedIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[ObservedItem] = Field(max_length=8)


@router.post("/replay-duration/observed")
def replay_duration_observed(body: ObservedIn, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    """Leitura do motor (`--check`) informada pelo agente para RECONCILIAR o valor inicial/deriva.

    Só registra o que o motor tem; não cria pedido, não confirma, não muda estado/versão de pedido e nunca toca court_settings.
    Quadra de outro servidor/arena ou valor fora das opções permitidas (REPLAY_DURATION_OPTIONS: 10/15/20/21/30) é ignorado e listado em `ignored`."""
    s = _server(db, ag)
    accepted, ignored = [], []
    for it in body.items:
        court = db.query(Court).filter_by(arena_id=s.arena_id, local_court_key=it.courtKey).first()
        cur = rdur.court_server(db, court) if court else None
        if not court or not cur or cur.id != s.id:
            ignored.append({"courtKey": it.courtKey, "reason": "quadra não vinculada a este servidor"})
        elif not rdur.valid_seconds(it.observedS):
            ignored.append({"courtKey": it.courtKey, "reason": "valor fora das opções " + rdur.options_text("/", "/")})
        else:
            rdur.record_observation(db, court, s, it.observedS)
            accepted.append(it.courtKey)
    db.commit()
    return {"ok": True, "accepted": accepted, "ignored": ignored}


@router.post("/replay-duration/{court_key}/result")
def replay_duration_result(court_key: str, body: DurationResult, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    """Confirmação do AGENTE. 'applied' exige ok=true E observedS (lido do motor) igual ao valor pedido, na versão corrente.

    Versão antiga => 409 sem alterar nada. Mesmo desfecho repetido => idempotente. Nunca sai de um estado final por reenvio."""
    s = _server(db, ag)
    court = db.query(Court).filter_by(arena_id=s.arena_id, local_court_key=court_key).first()
    row = db.get(CourtReplayDuration, court.id) if court else None
    cur = rdur.court_server(db, court) if court else None
    if not row or row.requested_s is None or row.server_id != s.id or not cur or cur.id != s.id:
        raise HTTPException(404, {"code": "not_found", "message": "pedido de duração não encontrado para este servidor"})
    if body.version != row.version:
        raise HTTPException(409, {"code": "stale_version", "message": "versão substituída por um pedido mais novo; resultado ignorado",
                                  "currentVersion": row.version})
    if body.requestedS != row.requested_s:
        raise HTTPException(422, {"code": "mismatch", "message": "valor informado difere do pedido desta versão"})
    if row.state in ("applied", "failed"):
        return {"ok": True, "status": row.state, "duplicate": True}
    now = utcnow()
    if body.ok:
        if body.observedS != row.requested_s or not rdur.valid_seconds(body.observedS):
            raise HTTPException(422, {"code": "unconfirmed", "message": "aplicação só é aceita com o valor lido do motor igual ao pedido"})
        row.state, row.applied_s, row.applied_version, row.applied_at, row.error = "applied", body.observedS, row.version, now, None
    else:
        row.state, row.applied_at = "failed", None
        row.applied_s = body.observedS if rdur.valid_seconds(body.observedS) else None
        row.error = rc.redact(body.error or "falha ao aplicar")[:300]
    db.add(ServerEvent(server_id=s.id, arena_id=s.arena_id, kind="config_applied" if body.ok else "config_failed",
                       detail=f"duração {court_key} v{row.version}: {row.state}"[:300]))
    audit.record(db, None, s.arena_id, "agent.replay_duration_" + row.state, "court", court.id,
                 {"version": row.version, "seconds": row.requested_s, "observed": body.observedS})
    db.commit()
    return {"ok": True, "status": row.state}



@router.get("/pending")
def pending(ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    return _pending_revision("full", ag, db)


@router.get("/replay-window-pending")
def replay_window_pending(ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    return _pending_revision(rc.REPLAY_WINDOW_SCOPE, ag, db)


def _pending_revision(scope: str, ag: ArenaAgent, db: Session):
    """Entrega apenas revisões do escopo solicitado pelo agente."""
    s = _server(db, ag)
    rc.sweep_stale(db, s)
    rows = (db.query(ConfigRevision).filter(ConfigRevision.server_id == s.id, ConfigRevision.status.in_(("pendente", "enviado")))
            .order_by(ConfigRevision.version.desc()))
    rev = next((r for r in rows if rc.revision_scope(json.loads(r.snapshot_json)) == scope), None)
    if not rev:
        db.commit()
        return Response(status_code=204)
    if rev.status == "pendente":
        rev.status, rev.sent_at = "enviado", utcnow()
    snap = json.loads(rev.snapshot_json)
    secrets, assets = {}, []
    for c in snap["courts"]:
        cam = c.get("camera")
        if cam and cam["hasSecret"]:
            row = db.get(Camera, cam["id"])
            pw = secretbox.unseal(row.secret_enc) if row and row.arena_id == s.arena_id else None
            secrets[cam["id"]] = {"username": cam["username"], "password": pw, "version": cam["secretVersion"], "ok": pw is not None}
        for orient in ("horizontal", "vertical"):
            f = c.get("frames", {}).get(orient)
            if f:
                assets.append({"versionId": f["versionId"], "sha256": f["sha256"], "bytes": f["bytes"], "url": f"/remote/assets/{f['versionId']}"})
    db.commit()
    return Response(json.dumps({"id": rev.id, "version": rev.version, "allowRestart": rev.allow_restart, "snapshot": snap, "secrets": secrets, "assets": assets}),
                    media_type="application/json", headers={"Cache-Control": "no-store"})


@router.post("/{version}/received")
def received(version: int, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    s = _server(db, ag)
    r = _rev(db, s, version)
    if r.status in ("pendente", "enviado"):
        r.status, r.received_at = "recebido", utcnow()
        db.commit()
    return {"ok": True, "status": r.status}


@router.post("/{version}/progress")
def progress(version: int, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    s = _server(db, ag)
    r = _rev(db, s, version)
    if r.status in ("pendente", "enviado", "recebido"):
        r.status = "aplicando"
        db.commit()
    return {"ok": True, "status": r.status}


class Item(BaseModel):
    kind: str = Field(max_length=20)
    key: str = Field("", max_length=80)
    ok: bool
    message: str = Field("", max_length=300)
    restartRequired: bool = False


class ResultIn(BaseModel):
    status: str = Field(pattern=r"^(aplicado|falha)$")
    activeVersion: int = Field(ge=0)
    items: list[Item] = Field(default_factory=list, max_length=200)
    error: str | None = Field(None, max_length=400)
    rolledBack: bool = False


@router.post("/{version}/result")
def result(version: int, body: ResultIn, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    """Confirmação do AGENTE: somente aqui a versão passa a 'aplicada'. Idempotente para o mesmo desfecho; nunca volta de estado final."""
    s = _server(db, ag)
    r = _rev(db, s, version)
    if r.status in ("aplicado", "falha"):
        return {"ok": True, "status": r.status, "duplicate": True}
    if r.status in ("substituido", "revertido"):
        raise HTTPException(409, "esta versão foi substituída; o resultado foi ignorado")
    scope = rc.revision_scope(json.loads(r.snapshot_json))
    if scope == rc.REPLAY_WINDOW_SCOPE and body.status == "aplicado" and body.activeVersion != version:
        raise HTTPException(422, "confirmação deve indicar a própria revisão de duração")
    top = rc.latest(db, s.id)
    if body.activeVersion > (top.version if top else 0):
        raise HTTPException(422, "versão ativa informada não existe")
    r.status, r.finished_at = body.status, utcnow()
    r.error = rc.redact(body.error)[:400] if body.error else None
    r.result_json = json.dumps({"items": [i.model_dump() for i in body.items], "rolledBack": body.rolledBack, "activeVersion": body.activeVersion})[:MAX_RESULT]
    if scope == "full":
        s.applied_version = body.activeVersion
    if body.status == "aplicado":
        for old in db.query(ConfigRevision).filter(ConfigRevision.server_id == s.id, ConfigRevision.status == "aplicado", ConfigRevision.version < r.version):
            if rc.revision_scope(json.loads(old.snapshot_json)) == scope:
                old.status = "substituido"
    kind = "config_applied" if body.status == "aplicado" else "config_failed"
    db.add(ServerEvent(server_id=s.id, arena_id=s.arena_id, kind=kind, detail=f"v{version}" + ("" if body.status == "aplicado" else f": {r.error or 'falha'}")[:200]))
    audit.record(db, None, s.arena_id, "agent.config_" + body.status, "server", s.id, {"version": version, "active": body.activeVersion, "rolledBack": body.rolledBack})
    db.commit()
    return {"ok": True, "status": r.status}


@router.get("/assets/{version_id}")
def asset(version_id: str, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    """Arquivo de moldura. Só da PRÓPRIA arena e somente se referenciado por uma revisão deste servidor."""
    s = _server(db, ag)
    v = db.get(FrameVersion, version_id)
    if not v or v.arena_id != s.arena_id:
        raise HTTPException(404, "arquivo não encontrado")
    revs = db.query(ConfigRevision).filter_by(server_id=s.id).order_by(ConfigRevision.version.desc()).limit(25).all()
    # Autorizar a versao selecionada em quadra ativa do mesmo servidor.
    # Continua proibido acessar molduras de outras arenas.
    live = rc.build_snapshot(db, s)
    linked = any(
        court["active"] and court["frames"]["enabled"]
        and any(
            court["frames"].get(orient)
            and court["frames"][orient].get("versionId") == version_id
            for orient in court["replay"]["formats"]
        )
        for court in live["courts"]
    )

    if not linked and not any(
        version_id in r.snapshot_json for r in revs
    ):
        raise HTTPException(404, "arquivo não encontrado")
    data = storage.path_for(v.storage_key).read_bytes()
    return Response(data, media_type="image/png", headers={"X-Sha256": v.sha256, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


# ------------------------------------------------------------------ tarefas
@router.get("/tasks/next")
def next_task(kinds: str | None = None, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    """`kinds` (lista separada por vírgula) filtra o que o agente aceita. Sem o filtro, tarefas de teste com captura real (`ad_test_clip`)
    NÃO são entregues: agentes antigos nunca recebem um tipo que não conhecem."""
    s = _server(db, ag)
    wanted = [k for k in (kinds or "").split(",") if k and len(k) <= 24][:8]
    now = utcnow()
    for t in db.query(AgentTask).filter(AgentTask.server_id == s.id, AgentTask.status.in_(("pending", "delivered")), AgentTask.expires_at < now):
        t.status, t.finished_at, t.error = "expired", now, "o agente não respondeu a tempo"
    q = db.query(AgentTask).filter(AgentTask.server_id == s.id, AgentTask.status == "pending", AgentTask.expires_at >= now)
    q = q.filter(AgentTask.kind.in_(wanted)) if wanted else q.filter(AgentTask.kind != "ad_test_clip")
    t = q.order_by(AgentTask.created_at).first()
    if not t:
        db.commit()
        return Response(status_code=204)
    t.status, t.delivered_at = "delivered", now
    params = json.loads(t.params_json)
    if t.kind == "camera_test":
        cam = db.get(Camera, params["cameraId"])
        if not cam or cam.arena_id != s.arena_id:
            t.status, t.finished_at, t.error = "failed", now, "câmera não encontrada"
            db.commit()
            return Response(status_code=204)
        params["camera"] = {"host": cam.host, "port": cam.rtsp_port, "transport": cam.transport, "path": cam.rtsp_path, "username": cam.username,
                            "password": secretbox.unseal(cam.secret_enc), "width": cam.width, "height": cam.height, "fps": cam.fps, "codec": cam.codec}
    db.commit()
    return Response(json.dumps({"id": t.id, "kind": t.kind, "params": params}), media_type="application/json", headers={"Cache-Control": "no-store"})


class TaskResult(BaseModel):
    ok: bool
    result: dict = Field(default_factory=dict)
    error: str | None = Field(None, max_length=300)
    snapshotJpegB64: str | None = Field(None, max_length=600_000)


@router.post("/tasks/{task_id}/result")
def task_result(task_id: str, body: TaskResult, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    s = _server(db, ag)
    t = db.get(AgentTask, task_id)
    if not t or t.server_id != s.id:
        raise HTTPException(404, "tarefa não encontrada")
    if t.status != "delivered":
        return {"ok": True, "duplicate": True}
    secrets = []
    params = json.loads(t.params_json)
    if t.kind == "camera_test":
        cam = db.get(Camera, params.get("cameraId", ""))
        if cam:
            secrets = [secretbox.unseal(cam.secret_enc) or "", cam.username]
    clean = rc.redact_obj(body.result, secrets)
    t.result_json = json.dumps(clean)[:MAX_RESULT]
    t.error = rc.redact(body.error or "", secrets)[:300] or None
    t.status, t.finished_at = ("done" if body.ok else "failed"), utcnow()
    if t.kind == "camera_test" and cam:
        cam.last_test_json = json.dumps({"at": utcnow().isoformat() + "Z", "ok": body.ok, "code": clean.get("code"), "message": clean.get("message"),
                                         "stream": clean.get("stream")})[:2000]
        if body.snapshotJpegB64:
            try:
                raw = base64.b64decode(body.snapshotJpegB64, validate=True)
            except ValueError:
                raw = b""
            if raw[:3] == b"\xff\xd8\xff" and len(raw) <= 450_000:
                key = storage.make_key(cam.arena_id, "camtest", f"{cam.id}.jpg")
                storage.ensure_parent(key).write_bytes(raw)
    db.commit()
    return {"ok": True}


class InventoryIn(BaseModel):
    os: str | None = Field(None, max_length=120)
    capabilities: dict = Field(default_factory=dict)
    devices: dict = Field(default_factory=dict)
    services: list[dict] = Field(default_factory=list, max_length=60)
    controllers: list[dict] = Field(default_factory=list, max_length=40)
    events: list[dict] = Field(default_factory=list, max_length=100)


@router.post("/inventory")
def inventory(body: InventoryIn, ag: ArenaAgent = Depends(bound), db: Session = Depends(get_db)):
    """Dispositivos detectados, serviços autorizados e capacidades (sem segredos)."""
    s = _server(db, ag)
    data = rc.redact_obj(body.model_dump())
    raw = json.dumps(data)
    if len(raw) > 90_000:
        raise HTTPException(413, "inventário grande demais")
    s.inventory_json, s.inventory_at = raw, utcnow()
    from ..models import Controller, ControllerInput
    for ev in body.events:      # último acionamento por entrada (atualiza o Portal)
        ref, ts = str(ev.get("input", ""))[:40], ev.get("at")
        if ref and isinstance(ts, (int, float)):
            from datetime import datetime
            row = (db.query(ControllerInput).join(Controller, Controller.id == ControllerInput.controller_id)
                   .filter(Controller.server_id == s.id, ControllerInput.input_ref == ref).first())
            if row:
                row.last_event_at = datetime.utcfromtimestamp(ts)
    rc.record_state(db, s)
    db.commit()
    return {"ok": True}
