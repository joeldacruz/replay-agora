"""Portal — "Personalização da Arena": visão geral, galeria de molduras, APLICAR em um único passo (agora / agendar / padrão), sincronização
por recibo do agente e vídeo de teste privado.

Evolui a infraestrutura de agenda EXISTENTE (vibe_schedule): não cria agendamento paralelo e não altera silenciosamente a agenda — toda
mudança que afeta programação vigente exige escolha explícita e é descrita ao administrador antes de confirmar. Concorrência por revisão
(`expectedRevisions`), auditoria e validações de segurança foram mantidas; sucesso só é informado quando TODAS as escritas deram certo.
"""
import fcntl
import hashlib
import json
import os
import re
import tempfile
from datetime import timedelta

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy.orm import Session

from .. import ad_rules, ad_service as svc, audit, personalization_rules as pr, storage
from ..db import get_db, utcnow
from ..deps import Auth, platform_auth
from ..models import AdCampaign, AdCourtSync, AdSponsor, AuditLog, Court, CourtSetting, Frame, FrameAdSlot, FrameVersion
from ..ratelimit import RateLimiter
from . import vibe_schedule as vs
from .agent import bound
from .serializers import iso

router = APIRouter(prefix="/api/platform", tags=["portal-personalization"])
agent_router = APIRouter(prefix="/api/agent/v1/remote", tags=["ad-agent"])
writes = RateLimiter(120, 60)
heavy = RateLimiter(20, 60)
HEX32 = re.compile(r"^[0-9a-f]{32}\Z")


# ------------------------------------------------------------------------------------------------ leitura da agenda existente
def schedule_courts(db: Session, arena_id: str) -> list[Court]:
    return [c for c in svc.courts_of_arena(db, arena_id) if c.local_court_key in vs.COURT_FILES and c.status == "active"]


def read_schedule(court: Court) -> tuple[dict | None, str | None, str | None]:
    """(agenda, revisão, erro). Falha de leitura não derruba a tela: vira `erro` legível."""
    try:
        data, rev = vs._read(court)
        return data, rev, None
    except vs.HTTPException as exc:
        return None, None, str(exc.detail)


def _names(db: Session, arena_id: str) -> dict[str, str]:
    return {f.id: f.name for f in db.query(Frame).filter(Frame.arena_id == arena_id, Frame.deleted_at.is_(None))}


def _frame_brief(db: Session, fid: str | None, names: dict[str, str]) -> dict | None:
    return {"id": fid, "name": names.get(fid, "Moldura removida"), "imageUrl": f"/api/platform/frames/{fid}/image"} if fid else None


def expected_for_court(db: Session, court: Court, now=None) -> dict | None:
    """O que a central entregaria à quadra AGORA: revisão da agenda + (versionId, sha256) efetivos (derivada, se houver publicidade)."""
    data, rev, error = read_schedule(court)
    if not data or rev in (None, "new"):
        return None
    today = ad_rules.today_sp(now)
    fid, source = pr.effective_frame(data, today)
    f = db.get(Frame, fid) if fid else None
    if not f or f.deleted_at or f.arena_id != court.arena_id:
        return None
    v = svc.current_version(db, f)
    d = svc.derived_for(db, court, v, today)
    return {"revision": rev, "frameId": f.id, "source": source, "versionId": d["id"] if d else v.id, "sha256": d["sha256"] if d else v.sha256,
            "hasAds": bool(d)}


def court_sync(db: Session, court: Court, now=None) -> dict:
    try:
        exp = expected_for_court(db, court, now)
    except Exception:
        exp = None
    st = svc.sync_state(db.get(AdCourtSync, court.id), exp, now)
    return {**st, "expected": ({"frameId": exp["frameId"], "hasAds": exp["hasAds"]} if exp else None)}


# ------------------------------------------------------------------------------------------------ visão geral
def _court_overview(db: Session, court: Court, names: dict, today) -> dict:
    data, rev, error = read_schedule(court)
    row = {"id": court.id, "label": court.label, "key": court.local_court_key, "scheduleError": error, "revision": rev}
    if data is None:
        return {**row, "effective": None, "schedule": None, "nextChange": None, "slots": [], "sync": {"state": "unconfigured"}}
    fid, source = pr.effective_frame(data, today)
    nxt = pr.next_change(data, today)
    row["effective"] = {"frame": _frame_brief(db, fid, names), "source": source}
    row["schedule"] = {"enabled": data["enabled"], "default": _frame_brief(db, data["defaultFrameId"], names),
                       "slots": [{**s, "frameName": names.get(s["frameId"], "Moldura removida")} for s in data["slots"]]}
    row["nextChange"] = {"date": nxt["date"], "frame": _frame_brief(db, nxt["frameId"], names)} if nxt else None
    ver = None
    f = db.get(Frame, fid) if fid else None
    if f and not f.deleted_at:
        try:
            ver = svc.current_version(db, f)
        except Exception:
            ver = None
    smap = svc.slot_map(db, ver.id) if ver else {}
    camps = {c.slot_number: c for c in svc.active_campaigns_for_court(db, court, today)}
    row["slots"] = [{"slot": n, "mapped": n in smap, "campaign": (
        {"id": camps[n].id, "sponsor": db.get(AdSponsor, camps[n].sponsor_id).name, "end": camps[n].end_date.isoformat() if camps[n].end_date else None}
        if n in camps else None)} for n in (1, 2, 3, 4)]
    row["sync"] = court_sync(db, court)
    return row


@router.get("/arenas/{arena_id}/personalization/overview")
def overview(arena_id: str, courtIds: str | None = Query(None, max_length=1200), a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    arena = svc.arena_or_404(db, arena_id)
    ids = [x for x in (courtIds or "").split(",") if x] or None
    all_courts = schedule_courts(db, arena_id)
    if ids is not None:
        courts = svc.courts_of_arena(db, arena_id, ids)
        courts = [c for c in courts if c in all_courts]
    else:
        courts = all_courts
    names, today = _names(db, arena_id), ad_rules.today_sp()
    return {"arena": {"id": arena.id, "name": arena.name}, "today": today.isoformat(), "timezone": ad_rules.TZ,
            "courts": [_court_overview(db, c, names, today) for c in courts],
            "unsupportedCourts": [{"id": c.id, "label": c.label} for c in svc.courts_of_arena(db, arena_id) if c not in all_courts],
            "campaignsToday": sum(1 for c in db.query(AdCampaign).filter_by(arena_id=arena_id).all()
                                  if ad_rules.is_active(c.start_date, c.end_date, c.enabled, c.draft, today))}


# ------------------------------------------------------------------------------------------------ galeria de molduras
def frame_usage_map(db: Session, arena_id: str, today) -> dict[str, list[str]]:
    use: dict[str, list[str]] = {}
    for c in schedule_courts(db, arena_id):
        data, _, _ = read_schedule(c)
        if not data:
            continue
        ids = {data["defaultFrameId"]} | {s["frameId"] for s in data["slots"] if _dt(s["end"]) >= today}
        for fid in ids - {None}:
            use.setdefault(fid, []).append(c.label)
    return use


def _dt(s):
    from datetime import date
    return date.fromisoformat(s)


@router.get("/arenas/{arena_id}/personalization/frames")
def gallery(arena_id: str, archived: bool = False, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    svc.arena_or_404(db, arena_id)
    today = ad_rules.today_sp()
    use = frame_usage_map(db, arena_id, today)
    out = []
    for f in db.query(Frame).filter(Frame.arena_id == arena_id, Frame.deleted_at.is_(None)).order_by(Frame.name):
        if bool(not f.available) != bool(archived):
            continue
        v = db.get(FrameVersion, f.current_version_id) if f.current_version_id else None
        mapped = len(svc.slot_map(db, v.id)) if v else 0
        out.append({"id": f.id, "name": f.name, "orientation": f.orientation, "archived": not f.available, "imageUrl": f"/api/platform/frames/{f.id}/image",
                    "width": v.width if v else None, "height": v.height if v else None, "adSlotsMapped": mapped, "supportsAds": mapped > 0,
                    "usedBy": use.get(f.id, []), "applicable": bool(v and f.orientation == "vertical" and (v.width, v.height) == (1080, 1920))})
    return out


class FrameNameIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, pattern=r"^[^\x00-\x1f<>]{2,80}$")


@router.post("/frames/{frame_id}/duplicate", status_code=201)
def duplicate_frame(frame_id: str, body: FrameNameIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    """Copia a moldura (arquivo + composição + mapa de espaços) como NOVA moldura da mesma arena; a original não é tocada."""
    writes.check(a.user.id)
    f = svc.frame_or_404(db, frame_id)
    v = svc.current_version(db, f)
    base = (body.name or f"{f.name} (cópia)").strip()[:80]
    name, n = base, 2
    while db.query(Frame).filter(Frame.arena_id == f.arena_id, Frame.name == name, Frame.deleted_at.is_(None)).first():
        name, n = f"{base[:74]} ({n})", n + 1
    png = svc._read_png(v.storage_key, v.sha256)
    nf = Frame(arena_id=f.arena_id, name=name, description=f.description, orientation=f.orientation, kind=f.kind, court_id=f.court_id, created_by=a.user.id)
    db.add(nf)
    db.flush()
    key = storage.make_key(f.arena_id, "frames", f"{nf.id}-v1.png")
    storage.ensure_parent(key).write_bytes(png)
    nv = FrameVersion(frame_id=nf.id, arena_id=f.arena_id, version=1, storage_key=key, sha256=v.sha256, bytes=v.bytes, width=v.width, height=v.height,
                      window_json=v.window_json, layout_json=v.layout_json, note=f"cópia de '{f.name}'", created_by=a.user.id)
    db.add(nv)
    db.flush()
    nf.current_version_id = nv.id
    for n_, s in svc.slot_map(db, v.id).items():
        db.add(FrameAdSlot(frame_version_id=nv.id, slot_number=n_, geometry_json=json.dumps(s["geometry"], sort_keys=True, separators=(",", ":")),
                           appearance_json=json.dumps(s["appearance"], sort_keys=True, separators=(",", ":"))))
    audit.record(db, a.user.id, f.arena_id, "platform.frame_duplicate", "frame", nf.id, {"from": f.id, "name": name})
    db.commit()
    return {"id": nf.id, "name": nf.name}


@router.post("/frames/{frame_id}/archive")
def archive_frame(frame_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    """Arquivar = esconder da galeria (reversível). Recusa se a moldura está em uso na programação ou nas quadras."""
    writes.check(a.user.id)
    f = svc.frame_or_404(db, frame_id)
    today = ad_rules.today_sp()
    uses = frame_usage_map(db, f.arena_id, today).get(f.id, [])
    in_court = [c.label for c, _ in db.query(Court, CourtSetting).join(CourtSetting, CourtSetting.court_id == Court.id)
                .filter(Court.arena_id == f.arena_id, (CourtSetting.frame_h_id == f.id) | (CourtSetting.frame_v_id == f.id))]
    if uses or in_court:
        raise svc.err(409, "frame_in_use", "A moldura está em uso na programação ou nas quadras: troque-a antes de arquivar.",
                      courts=sorted(set(uses) | set(in_court)))
    f.available = False
    audit.record(db, a.user.id, f.arena_id, "platform.frame_archive", "frame", f.id, {"name": f.name})
    db.commit()
    return {"id": f.id, "archived": True}


@router.post("/frames/{frame_id}/unarchive")
def unarchive_frame(frame_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    writes.check(a.user.id)
    f = svc.frame_or_404(db, frame_id)
    f.available = True
    audit.record(db, a.user.id, f.arena_id, "platform.frame_unarchive", "frame", f.id, {"name": f.name})
    db.commit()
    return {"id": f.id, "archived": False}


@router.get("/frames/{frame_id}/history")
def frame_history(frame_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    f = svc.frame_or_404(db, frame_id)
    versions = [{"version": v.version, "note": v.note, "createdAt": iso(v.created_at), "sha256": v.sha256, "width": v.width, "height": v.height,
                 "adSlotsMapped": len(svc.slot_map(db, v.id))}
                for v in db.query(FrameVersion).filter_by(frame_id=f.id).order_by(FrameVersion.version.desc())]
    events = [{"action": e.action, "at": iso(e.created_at), "actorId": e.actor_id} for e in
              db.query(AuditLog).filter(AuditLog.arena_id == f.arena_id, AuditLog.resource_id == f.id).order_by(AuditLog.created_at.desc()).limit(50)]
    return {"frameId": f.id, "name": f.name, "versions": versions, "events": events}


# ------------------------------------------------------------------------------------------------ APLICAR (um único passo)
class ApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    frameId: str = Field(min_length=8, max_length=40)
    mode: str = Field(pattern=r"^(now|schedule|default)$")
    courtIds: list[str] | str = "all"
    start: str | None = None
    end: str | None = None
    conflict: str | None = Field(None, pattern=r"^(replace|temporary)$")
    expectedRevisions: dict[str, str] = Field(default_factory=dict)
    dryRun: StrictBool = False


def _targets(db: Session, arena_id: str, court_ids) -> list[Court]:
    avail = schedule_courts(db, arena_id)
    if court_ids == "all":
        if not avail:
            raise svc.err(422, "no_courts", "Esta arena não possui quadras com programação de molduras.")
        return avail
    if not isinstance(court_ids, list) or not court_ids or len(court_ids) > 64:
        raise svc.err(422, "invalid_courts", "Selecione ao menos uma quadra.")
    chosen = svc.courts_of_arena(db, arena_id, court_ids)
    bad = [c.label for c in chosen if c not in avail]
    if bad:
        raise svc.err(422, "court_not_supported", "Estas quadras não têm programação de molduras: " + ", ".join(bad))
    return chosen


def _check_frame(db: Session, court: Court, fid: str):
    f = svc.frame_or_404(db, fid, court.arena_id)
    if not f.available:
        raise svc.err(422, "frame_archived", "A moldura está arquivada.")
    vs._frame(db, court, fid)                                           # mesmas regras do módulo existente (vertical 1080×1920, SHA, janela)
    return f


def build_plans(db: Session, arena_id: str, body: ApplyIn, today) -> tuple[list[dict], bool]:
    names = _names(db, arena_id)
    courts = _targets(db, arena_id, body.courtIds)
    plans, needs = [], False
    for c in courts:
        _check_frame(db, c, body.frameId)
        data, rev, error = read_schedule(c)
        if data is None:
            raise svc.err(503, "schedule_unreadable", f"Não foi possível ler a programação de {c.label}: {error}")
        item = {"courtId": c.id, "label": c.label, "revision": rev, "needsChoice": None}
        try:
            plan = pr.plan_apply(data, body.frameId, body.mode, today, start=body.start, end=body.end, conflict=body.conflict, names=names)
            item.update(plan=plan, changes=plan["changes"], unchanged=plan["unchanged"])
        except pr.NeedsChoice as exc:
            needs = True
            item.update(needsChoice={"kind": exc.kind, "message": exc.message, "options": exc.options}, changes=[], plan=None, unchanged=False)
        except ValueError as exc:
            raise svc.err(422, "invalid_plan", f"{c.label}: {exc}") from None
        # publicidades vigentes: avisa se a nova moldura não tiver os espaços mapeados
        v = svc.current_version(db, svc.frame_or_404(db, body.frameId))
        smap = svc.slot_map(db, v.id)
        missing = sorted({x.slot_number for x in svc.active_campaigns_for_court(db, c, today) if x.slot_number not in smap})
        item["adsCarryOver"] = {"ok": not missing, "missingSlots": missing,
                                "message": None if not missing else "A nova moldura não tem estes espaços de publicidade mapeados: "
                                + ", ".join(f"Espaço {n:02d}" for n in missing) + ". Essas publicidades não aparecerão nela."}
        plans.append(item)
    return plans, needs


def _write_all(db: Session, user_id: str, arena_id: str, items: list[dict], courts_by_id: dict[str, Court], body: ApplyIn) -> list[dict]:
    """Escrita ATÔMICA de todas as quadras: confere revisões sob trava, grava e, se qualquer etapa falhar, restaura os arquivos anteriores."""
    vs.BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if vs.BASE.is_symlink() or vs.BASE.stat().st_mode & 0o077:
        raise svc.err(503, "schedule_dir_insecure", "A pasta de programação não está protegida adequadamente.")
    lock_path = vs.BASE / ".lock"
    if lock_path.is_symlink():
        raise svc.err(503, "lock_invalid", "Trava de programação inválida.")
    results, old, written = [], {}, []
    with lock_path.open("a+b") as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        for it in items:
            c = courts_by_id[it["courtId"]]
            _, rev = vs._read(c)
            if rev != body.expectedRevisions.get(c.id):
                raise svc.err(409, "version_conflict", f"A programação de {c.label} foi alterada por outra pessoa. Os dados foram recarregados; confirme novamente.",
                              courtId=c.id, currentRevision=rev)
        try:
            for it in items:
                c = courts_by_id[it["courtId"]]
                path = vs.BASE / vs.COURT_FILES[c.local_court_key]
                old[path] = path.read_bytes() if path.exists() else None
                record = {"arenaId": c.arena_id, "courtId": c.id, **it["plan"]["schedule"], "updatedAt": utcnow().isoformat() + "Z"}
                raw = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
                fd, name = tempfile.mkstemp(prefix=".agenda-", dir=vs.BASE)
                try:
                    os.fchmod(fd, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        f.write(raw)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(name, path)
                finally:
                    if os.path.exists(name):
                        os.unlink(name)
                written.append(path)
                new_rev = hashlib.sha256(raw).hexdigest()
                audit.record(db, user_id, c.arena_id, "platform.vibe_schedule_saved", "court", c.id,
                             {"courtKey": c.local_court_key, "enabled": it["plan"]["schedule"]["enabled"], "slots": len(it["plan"]["schedule"]["slots"]),
                              "defaultFrameId": it["plan"]["schedule"]["defaultFrameId"], "revision": new_rev})
                audit.record(db, user_id, c.arena_id, "platform.personalization_apply", "court", c.id,
                             {"frameId": body.frameId, "mode": body.mode, "conflict": body.conflict, "start": body.start, "end": body.end,
                              "changes": it["changes"], "revision": new_rev})
                results.append({"courtId": c.id, "label": c.label, "revision": new_rev, "changes": it["changes"]})
            db.commit()
        except BaseException:
            db.rollback()
            for path in written:                                          # nenhuma quadra fica meio-aplicada
                if old.get(path) is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(old[path])
                    os.chmod(path, 0o600)
            raise
    return results


@router.post("/arenas/{arena_id}/personalization/apply")
def apply_frame(arena_id: str, body: ApplyIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    """UM passo: `dryRun=true` devolve o plano (prévia das mudanças, escolhas necessárias, revisões); `dryRun=false` confirma e grava tudo ou nada."""
    writes.check(a.user.id)
    svc.arena_or_404(db, arena_id)
    today = ad_rules.today_sp()
    plans, needs = build_plans(db, arena_id, body, today)
    public = [{k: v for k, v in p.items() if k != "plan"} | ({"effectiveToday": p["plan"]["effectiveToday"], "nextChange": p["plan"]["nextChange"]}
                                                           if p["plan"] else {}) for p in plans]
    if body.dryRun:
        return {"dryRun": True, "needsChoice": needs, "courts": public}
    if needs:
        raise svc.err(409, "needs_choice", "Escolha como tratar a programação vigente antes de confirmar.", courts=public)
    missing = [p["label"] for p in plans if p["courtId"] not in body.expectedRevisions]
    if missing:
        raise svc.err(422, "missing_revisions", "Informe as revisões lidas na prévia para: " + ", ".join(missing))
    stale = [p for p in plans if body.expectedRevisions.get(p["courtId"]) != p["revision"]]
    if stale:
        raise svc.err(409, "version_conflict", "A programação mudou desde a prévia. Os dados foram recarregados; confirme novamente.",
                      courts=public, courtId=stale[0]["courtId"], currentRevision=stale[0]["revision"])
    todo = [p for p in plans if not p["unchanged"]]
    courts_by_id = {c.id: c for c in schedule_courts(db, arena_id)}
    results = _write_all(db, a.user.id, arena_id, todo, courts_by_id, body) if todo else []
    return {"dryRun": False, "applied": results, "unchanged": [p["label"] for p in plans if p["unchanged"]],
            "message": "Moldura aplicada na central. A arena confirma quando o agente sincronizar (veja o status por quadra).",
            "courts": public}


# ------------------------------------------------------------------------------------------------ sincronização (recibo real do agente)
@router.get("/arenas/{arena_id}/personalization/sync")
def sync_status(arena_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    svc.arena_or_404(db, arena_id)
    return [{"courtId": c.id, "label": c.label, **court_sync(db, c)} for c in schedule_courts(db, arena_id)]


class SyncRequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    courtIds: list[str] | str = "all"


@router.post("/arenas/{arena_id}/personalization/sync-request")
def request_sync(arena_id: str, body: SyncRequestIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    """Pede nova sincronização (o agente autenticado vê o pedido na próxima consulta); não força nada nos motores e não é confirmação."""
    writes.check(a.user.id)
    svc.arena_or_404(db, arena_id)
    courts = _targets(db, arena_id, body.courtIds)
    now = utcnow()
    for c in courts:
        svc.sync_row(db, c).sync_requested_at = now
        audit.record(db, a.user.id, arena_id, "platform.personalization_sync_request", "court", c.id, {"courtKey": c.local_court_key})
    db.commit()
    return {"requested": [c.label for c in courts], "at": now.isoformat() + "Z"}


class ReceiptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    versionId: str = Field(min_length=8, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    ok: StrictBool
    error: str | None = Field(None, max_length=300)


@agent_router.post("/vibe-schedule/{court_key}/receipt")
def agent_receipt(court_key: str, body: ReceiptIn, ag=Depends(bound), db: Session = Depends(get_db)):
    """Recibo do AGENTE: revisão da agenda + versionId + SHA-256 da moldura EFETIVAMENTE aplicada. A central só marca 'sincronizado'
    quando coincide com o que ela entregaria; qualquer divergência permanece como aguardando/falha."""
    court = vs._agent_court(db, ag, court_key)
    row = svc.sync_row(db, court)
    row.receipt_revision, row.receipt_version_id, row.receipt_frame_sha256 = body.revision, body.versionId, body.sha256
    row.receipt_ok, row.receipt_error, row.receipt_at, row.receipt_agent_id = body.ok, (body.error or None), utcnow(), ag.id
    audit.record(db, None, court.arena_id, "agent.personalization_receipt", "court", court.id,
                 {"courtKey": court_key, "ok": body.ok, "versionId": body.versionId, "sha256": body.sha256, "revision": body.revision})
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------------------------------------ vídeo de teste privado
class TestVideoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    courtId: str = Field(min_length=8, max_length=40)
    frameId: str | None = Field(None, min_length=8, max_length=40)
    day: str | None = None
    seconds: StrictInt = Field(6, ge=4, le=22)


@router.post("/arenas/{arena_id}/personalization/test-render", status_code=201)
def create_test_video(arena_id: str, body: TestVideoIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    heavy.check(a.user.id)
    svc.arena_or_404(db, arena_id)
    court = svc.courts_of_arena(db, arena_id, [body.courtId])[0]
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
    info = svc.make_test_video(db, court, svc.current_version(db, f), day, body.seconds)
    audit.record(db, a.user.id, arena_id, "platform.personalization_test_video", "court", court.id,
                 {"frameId": f.id, "videoId": info["id"], "slots": info["occupiedSlots"]})
    db.commit()
    return {**info, "url": f"/api/platform/arenas/{arena_id}/personalization/test-renders/{info['id']}"}


@router.get("/arenas/{arena_id}/personalization/test-renders/{render_id}")
def get_test_video(arena_id: str, render_id: str, download: bool = Query(False), a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    svc.arena_or_404(db, arena_id)
    if not HEX32.match(render_id):
        raise svc.err(404, "not_found", "Vídeo de teste não encontrado.")
    try:
        path = storage.path_for(storage.make_key(arena_id, "adtests", f"{render_id}.mp4"))
    except (ValueError, AssertionError):
        raise svc.err(404, "not_found", "Vídeo de teste não encontrado.") from None
    if not path.is_file():
        raise svc.err(404, "not_found", "Vídeo de teste não encontrado ou expirado.")
    import time
    if time.time() - path.stat().st_mtime > svc.TEST_VIDEO_TTL_S:                       # expira em 24 h mesmo antes da limpeza periódica
        try:
            path.unlink()
        except OSError:
            pass
        raise svc.err(404, "not_found", "Vídeo de teste não encontrado ou expirado.")
    if download:
        audit.record(db, a.user.id, arena_id, "platform.personalization_test_video_download", "arena", arena_id, {"videoId": render_id})
        db.commit()
    disp = 'attachment; filename="teste-privado.mp4"' if download else 'inline; filename="teste-privado.mp4"'
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Content-Disposition": disp})
