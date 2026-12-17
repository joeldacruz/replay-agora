"""Portal — Patrocinadores (publicidade por camada): patrocinadores, logos, campanhas por espaço (1–4), mapa de espaços das molduras e prévia.

Autenticação administrativa oficial (global_admin + MFA); toda escrita é auditada; campanhas usam `expectedRevision` (409 em conflito).
Isolamento por arena: nenhuma referência cruza arenas (patrocinador, logo, quadra, moldura). A moldura-base nunca é alterada.
"""
import hashlib
import json
from datetime import date

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy.orm import Session

from .. import ad_compose, ad_rules, ad_service as svc, audit, storage
from ..db import get_db, utcnow
from ..deps import Auth, platform_auth
from ..models import (AdCampaign, AdCampaignCourt, AdSlotTemplate, AdSponsor, AdSponsorAsset, Court, FrameAdSlot, FrameVersion)
from ..ratelimit import RateLimiter

router = APIRouter(prefix="/api/platform", tags=["portal-sponsors"])
writes = RateLimiter(120, 60)
uploads = RateLimiter(30, 60)
NAME_RE = r"^[^\x00-\x1f<>]{2,120}$"


def _rl(a: Auth, limiter: RateLimiter = writes) -> None:
    limiter.check(f"{a.user.id}")


def _day(v, field: str) -> date:
    try:
        return ad_rules.parse_day(v)
    except ValueError as exc:
        raise svc.err(422, "invalid_date", f"{field}: {exc}") from None


# ================================================================================================ patrocinadores e logos
class SponsorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=NAME_RE)
    notes: str = Field("", max_length=500)


class SponsorPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, pattern=NAME_RE)
    notes: str | None = Field(None, max_length=500)
    status: str | None = Field(None, pattern=r"^(active|inactive)$")


def asset_out(x: AdSponsorAsset) -> dict:
    return {"id": x.id, "version": x.version, "mime": x.mime_type, "bytes": x.bytes, "width": x.width, "height": x.height,
            "sha256": x.sha256, "createdAt": x.created_at.isoformat() + "Z"}


def sponsor_out(db: Session, s: AdSponsor, detail: bool = False) -> dict:
    assets = db.query(AdSponsorAsset).filter_by(sponsor_id=s.id).order_by(AdSponsorAsset.version.desc()).all()
    out = {"id": s.id, "arenaId": s.arena_id, "name": s.name, "status": s.status, "notes": s.notes,
           "currentAsset": asset_out(assets[0]) if assets else None, "createdAt": s.created_at.isoformat() + "Z"}
    if detail:
        out["assets"] = [asset_out(x) for x in assets]
        out["campaigns"] = [svc.campaign_out(db, c) for c in db.query(AdCampaign).filter_by(sponsor_id=s.id).order_by(AdCampaign.start_date.desc())]
    return out


@router.get("/arenas/{arena_id}/sponsors")
def list_sponsors(arena_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    svc.arena_or_404(db, arena_id)
    rows = db.query(AdSponsor).filter(AdSponsor.arena_id == arena_id, AdSponsor.deleted_at.is_(None)).order_by(AdSponsor.name).all()
    return [sponsor_out(db, s) for s in rows]


@router.post("/arenas/{arena_id}/sponsors", status_code=201)
def create_sponsor(arena_id: str, body: SponsorIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    _rl(a)
    svc.arena_or_404(db, arena_id)
    svc.lock_arena(db, arena_id)
    name = body.name.strip()
    if db.query(AdSponsor).filter(AdSponsor.arena_id == arena_id, AdSponsor.name == name, AdSponsor.deleted_at.is_(None)).first():
        raise svc.err(409, "duplicate_sponsor", "Já existe um patrocinador com este nome nesta arena.")
    s = AdSponsor(arena_id=arena_id, name=name, notes=body.notes.strip(), created_by=a.user.id)
    db.add(s)
    db.flush()
    audit.record(db, a.user.id, arena_id, "platform.ad_sponsor_create", "ad_sponsor", s.id, {"name": name})
    db.commit()
    return sponsor_out(db, s, detail=True)


@router.get("/sponsors/{sponsor_id}")
def get_sponsor(sponsor_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    return sponsor_out(db, svc.sponsor_or_404(db, sponsor_id), detail=True)


@router.patch("/sponsors/{sponsor_id}")
def patch_sponsor(sponsor_id: str, body: SponsorPatch, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    _rl(a)
    s = svc.sponsor_or_404(db, sponsor_id)
    svc.lock_arena(db, s.arena_id)
    ch = body.model_dump(exclude_unset=True)
    if "name" in ch:
        ch["name"] = ch["name"].strip()
        if db.query(AdSponsor).filter(AdSponsor.arena_id == s.arena_id, AdSponsor.name == ch["name"], AdSponsor.id != s.id,
                                      AdSponsor.deleted_at.is_(None)).first():
            raise svc.err(409, "duplicate_sponsor", "Já existe um patrocinador com este nome nesta arena.")
    if ch.get("status") == "inactive":
        active = [c for c in db.query(AdCampaign).filter_by(sponsor_id=s.id).all()
                  if ad_rules.phase(c.start_date, c.end_date, c.enabled, c.draft, ad_rules.today_sp()) in ("active", "scheduled")]
        if active:
            raise svc.err(409, "sponsor_in_use", "O patrocinador tem campanhas ativas ou agendadas: suspenda-as antes de inativá-lo.")
    for k, v in ch.items():
        setattr(s, k, v.strip() if isinstance(v, str) else v)
    s.updated_at = utcnow()
    audit.record(db, a.user.id, s.arena_id, "platform.ad_sponsor_update", "ad_sponsor", s.id, ch)
    db.commit()
    return sponsor_out(db, s, detail=True)


@router.post("/sponsors/{sponsor_id}/assets", status_code=201)
async def upload_asset(sponsor_id: str, file: UploadFile = File(...), a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    """Logo PNG/JPEG/WEBP (conteúdo validado de verdade). O ORIGINAL é preservado; uma versão normalizada é usada na composição.
    Nomes de armazenamento são gerados pelo servidor."""
    _rl(a, uploads)
    s = svc.sponsor_or_404(db, sponsor_id)
    data = await file.read(ad_compose.MAX_LOGO_BYTES + 1)
    info = ad_compose.load_logo(data)
    svc.lock_arena(db, s.arena_id)
    asset = save_asset(db, s, data, info, a.user.id, "platform.ad_asset_upload")
    db.commit()
    return asset_out(asset)


def save_asset(db: Session, s: AdSponsor, data: bytes, info: dict, user_id: str, action: str) -> AdSponsorAsset:
    """Grava original + versão normalizada (nomes gerados pelo servidor) e a linha ad_sponsor_assets. Compartilhado com o App da Arena."""
    n = db.query(AdSponsorAsset).filter_by(sponsor_id=s.id).count() + 1
    ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[info["mime"]]
    k_orig = storage.make_key(s.arena_id, "adlogos", f"{s.id}-v{n}-orig.{ext}")
    k_norm = storage.make_key(s.arena_id, "adlogos", f"{s.id}-v{n}-norm.png")
    storage.ensure_parent(k_orig).write_bytes(data)
    storage.ensure_parent(k_norm).write_bytes(info["norm_png"])
    asset = AdSponsorAsset(sponsor_id=s.id, arena_id=s.arena_id, storage_key=k_orig, sha256=info["sha256"], mime_type=info["mime"], bytes=len(data),
                           width=info["width"], height=info["height"], norm_storage_key=k_norm, norm_sha256=info["norm_sha256"], version=n,
                           created_by=user_id)
    db.add(asset)
    db.flush()
    audit.record(db, user_id, s.arena_id, action, "ad_sponsor", s.id, {"assetId": asset.id, "version": n, "sha256": info["sha256"],
                                                                        "bytes": len(data), "mime": info["mime"]})
    return asset


@router.get("/sponsor-assets/{asset_id}/image")
def asset_image(asset_id: str, kind: str = Query("norm", pattern=r"^(norm|original)$"), a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    x = svc.asset_or_404(db, asset_id)
    key, sha, mime = ((x.norm_storage_key, x.norm_sha256, "image/png") if kind == "norm" else (x.storage_key, x.sha256, x.mime_type))
    data = svc._read_png(key, sha)
    return Response(data, media_type=mime, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                                                    "Content-Disposition": "inline"})


# ================================================================================================ campanhas
class CampaignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sponsorId: str = Field(min_length=8, max_length=40)
    assetId: str | None = Field(None, min_length=8, max_length=40)
    slot: StrictInt = Field(ge=1, le=4)
    courtIds: list[str] | str = Field(default="all")
    start: str
    end: str | None = None
    noEnd: StrictBool = False
    enabled: StrictBool = True
    draft: StrictBool = False
    notes: str = Field("", max_length=500)
    placement: dict = Field(default_factory=dict)


class CampaignPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedRevision: StrictInt
    assetId: str | None = Field(None, min_length=8, max_length=40)
    slot: StrictInt | None = Field(None, ge=1, le=4)
    courtIds: list[str] | str | None = None
    start: str | None = None
    end: str | None = None
    noEnd: StrictBool | None = None
    enabled: StrictBool | None = None
    draft: StrictBool | None = None
    notes: str | None = Field(None, max_length=500)
    placement: dict | None = None


class RevisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedRevision: StrictInt


class RenewIn(RevisionIn):
    end: str | None = None
    noEnd: StrictBool = False


def _courts(db: Session, arena_id: str, court_ids) -> list[Court]:
    if court_ids == "all":
        rows = [c for c in svc.courts_of_arena(db, arena_id) if c.status == "active"]
        if not rows:
            raise svc.err(422, "no_courts", "A arena não possui quadras ativas.")
        return rows
    if not isinstance(court_ids, list) or not court_ids or len(court_ids) > 64 or any(not isinstance(i, str) or len(i) > 40 for i in court_ids):
        raise svc.err(422, "invalid_courts", "Selecione ao menos uma quadra.")
    return svc.courts_of_arena(db, arena_id, court_ids)


def _period(start: str, end: str | None, no_end: bool) -> tuple[date, date | None]:
    s = _day(start, "início")
    e = None if no_end or not end else _day(end, "encerramento")
    if not no_end and end is None:
        raise svc.err(422, "invalid_date", "Informe a data de encerramento ou marque 'sem prazo'.")
    try:
        ad_rules.validate_period(s, e)
    except ValueError as exc:
        raise svc.err(422, "invalid_date", str(exc)) from None
    return s, e


def _placement(p: dict) -> dict:
    return ad_compose.validate_placement(p)


def _latest_asset(db: Session, sponsor: AdSponsor) -> AdSponsorAsset:
    x = db.query(AdSponsorAsset).filter_by(sponsor_id=sponsor.id).order_by(AdSponsorAsset.version.desc()).first()
    if not x:
        raise svc.err(422, "no_asset", "Envie a logo do patrocinador antes de criar a campanha.")
    return x


@router.get("/arenas/{arena_id}/sponsor-campaigns")
def list_campaigns(arena_id: str, phase: str | None = Query(None, pattern=r"^(draft|suspended|scheduled|active|expired)$"),
                   slot: int | None = Query(None, ge=1, le=4), courtId: str | None = Query(None, max_length=40),
                   a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    svc.arena_or_404(db, arena_id)
    today = ad_rules.today_sp()
    out = []
    for c in db.query(AdCampaign).filter_by(arena_id=arena_id).order_by(AdCampaign.slot_number, AdCampaign.start_date).all():
        d = svc.campaign_out(db, c, today)
        if (phase and d["phase"] != phase) or (slot and c.slot_number != slot) or (courtId and courtId not in d["courtIds"]):
            continue
        out.append(d)
    return out


@router.post("/arenas/{arena_id}/sponsor-campaigns", status_code=201)
def create_campaign(arena_id: str, body: CampaignIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    _rl(a)
    svc.arena_or_404(db, arena_id)
    sponsor = svc.sponsor_or_404(db, body.sponsorId, arena_id)
    asset = svc.asset_or_404(db, body.assetId, arena_id) if body.assetId else _latest_asset(db, sponsor)
    if asset.sponsor_id != sponsor.id:
        raise svc.err(404, "asset_not_found", "Logo não encontrada.")
    start, end = _period(body.start, body.end, body.noEnd)
    placement = _placement(body.placement)
    svc.lock_arena(db, arena_id)
    courts = _courts(db, arena_id, body.courtIds)
    new = {"id": None, "slot": body.slot, "courts": {c.id for c in courts}, "start": start, "end": end, "enabled": body.enabled, "draft": body.draft}
    svc.assert_no_conflict(db, arena_id, new)
    c = AdCampaign(arena_id=arena_id, sponsor_id=sponsor.id, sponsor_asset_id=asset.id, slot_number=body.slot, start_date=start, end_date=end,
                   enabled=body.enabled, draft=body.draft, placement_json=json.dumps(placement, sort_keys=True), notes=body.notes.strip(),
                   created_by=a.user.id)
    db.add(c)
    db.flush()
    for ct in courts:
        db.add(AdCampaignCourt(campaign_id=c.id, court_id=ct.id))
    db.flush()
    audit.record(db, a.user.id, arena_id, "platform.ad_campaign_create", "ad_campaign", c.id,
                 {"sponsorId": sponsor.id, "slot": body.slot, "courts": sorted(new["courts"]), "start": start.isoformat(),
                  "end": end.isoformat() if end else None, "assetId": asset.id, "draft": body.draft})
    db.commit()
    return svc.campaign_out(db, c)


def _locked_campaign(db: Session, campaign_id: str, expected: int) -> AdCampaign:
    c = svc.campaign_or_404(db, campaign_id)
    svc.lock_arena(db, c.arena_id)
    db.refresh(c)
    if c.revision != expected:
        raise svc.err(409, "version_conflict", "A campanha foi alterada por outra pessoa. Os dados foram recarregados; confirme novamente.",
                      currentRevision=c.revision)
    return c


def _validate_and_apply(db: Session, c: AdCampaign, *, slot=None, courts=None, start=None, end=..., enabled=None, draft=None) -> dict:
    new = {"id": c.id, "slot": slot or c.slot_number, "courts": courts if courts is not None else set(svc.campaign_courts(db, c.id)),
           "start": start or c.start_date, "end": c.end_date if end is ... else end,
           "enabled": c.enabled if enabled is None else enabled, "draft": c.draft if draft is None else draft}
    svc.assert_no_conflict(db, c.arena_id, new)
    return new


@router.get("/sponsor-campaigns/{campaign_id}")
def get_campaign(campaign_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    return svc.campaign_out(db, svc.campaign_or_404(db, campaign_id))


@router.patch("/sponsor-campaigns/{campaign_id}")
def patch_campaign(campaign_id: str, body: CampaignPatch, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    _rl(a)
    c = _locked_campaign(db, campaign_id, body.expectedRevision)
    ch = body.model_dump(exclude_unset=True, exclude={"expectedRevision"})
    start = _day(ch["start"], "início") if "start" in ch and ch["start"] is not None else None
    end: object = ...
    if "end" in ch or ch.get("noEnd") is not None:
        end = None if ch.get("noEnd") else (_day(ch["end"], "encerramento") if ch.get("end") else c.end_date)
    new_start, new_end = start or c.start_date, (c.end_date if end is ... else end)
    try:
        ad_rules.validate_period(new_start, new_end)
    except ValueError as exc:
        raise svc.err(422, "invalid_date", str(exc)) from None
    courts = {x.id for x in _courts(db, c.arena_id, ch["courtIds"])} if ch.get("courtIds") is not None else None
    new = _validate_and_apply(db, c, slot=ch.get("slot"), courts=courts, start=start, end=end, enabled=ch.get("enabled"), draft=ch.get("draft"))
    if ch.get("assetId"):
        asset = svc.asset_or_404(db, ch["assetId"], c.arena_id)
        if asset.sponsor_id != c.sponsor_id:
            raise svc.err(404, "asset_not_found", "Logo não encontrada.")
        c.sponsor_asset_id = asset.id
    if "placement" in ch and ch["placement"] is not None:
        c.placement_json = json.dumps(_placement(ch["placement"]), sort_keys=True)
    c.slot_number, c.start_date, c.end_date, c.enabled, c.draft = new["slot"], new["start"], new["end"], new["enabled"], new["draft"]
    if "notes" in ch and ch["notes"] is not None:
        c.notes = ch["notes"].strip()
    if courts is not None:
        db.query(AdCampaignCourt).filter_by(campaign_id=c.id).delete()
        for cid in sorted(courts):
            db.add(AdCampaignCourt(campaign_id=c.id, court_id=cid))
    svc.touch(db, c)
    audit.record(db, a.user.id, c.arena_id, "platform.ad_campaign_update", "ad_campaign", c.id,
                 {k: v for k, v in ch.items() if k != "placement"} | ({"placement": True} if "placement" in ch else {}) | {"revision": c.revision})
    db.commit()
    return svc.campaign_out(db, c)


@router.post("/sponsor-campaigns/{campaign_id}/suspend")
def suspend_campaign(campaign_id: str, body: RevisionIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    _rl(a)
    c = _locked_campaign(db, campaign_id, body.expectedRevision)
    c.enabled = False
    svc.touch(db, c)
    audit.record(db, a.user.id, c.arena_id, "platform.ad_campaign_suspend", "ad_campaign", c.id, {"revision": c.revision})
    db.commit()
    return svc.campaign_out(db, c)


@router.post("/sponsor-campaigns/{campaign_id}/resume")
def resume_campaign(campaign_id: str, body: RevisionIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    _rl(a)
    c = _locked_campaign(db, campaign_id, body.expectedRevision)
    _validate_and_apply(db, c, enabled=True)                        # ao retomar, o espaço pode ter sido ocupado: reconfere
    c.enabled = True
    svc.touch(db, c)
    audit.record(db, a.user.id, c.arena_id, "platform.ad_campaign_resume", "ad_campaign", c.id, {"revision": c.revision})
    db.commit()
    return svc.campaign_out(db, c)


@router.post("/sponsor-campaigns/{campaign_id}/renew")
def renew_campaign(campaign_id: str, body: RenewIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    """Renova o prazo (novo encerramento ou sem prazo) sem criar outra campanha e sem tocar na moldura."""
    _rl(a)
    c = _locked_campaign(db, campaign_id, body.expectedRevision)
    if not body.noEnd and not body.end:
        raise svc.err(422, "invalid_date", "Informe o novo encerramento ou marque 'sem prazo'.")
    end = None if body.noEnd else _day(body.end, "encerramento")
    try:
        ad_rules.validate_period(c.start_date, end)
    except ValueError as exc:
        raise svc.err(422, "invalid_date", str(exc)) from None
    _validate_and_apply(db, c, end=end, enabled=True, draft=False)
    c.end_date, c.enabled, c.draft = end, True, False
    svc.touch(db, c)
    audit.record(db, a.user.id, c.arena_id, "platform.ad_campaign_renew", "ad_campaign", c.id, {"end": end.isoformat() if end else None, "revision": c.revision})
    db.commit()
    return svc.campaign_out(db, c)


# ================================================================================================ mapa de espaços das molduras
class SlotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slot: StrictInt = Field(ge=1, le=4)
    geometry: dict
    appearance: dict = Field(default_factory=lambda: {"fill": "#FFFFFF"})


class SlotsPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedRevision: str = Field(min_length=1, max_length=64)
    source: str = Field("custom", pattern=r"^(custom|previous|template)$")
    fromFrameId: str | None = Field(None, max_length=40)
    templateId: str | None = Field(None, max_length=40)
    slots: list[SlotIn] = Field(default_factory=list, max_length=4)
    saveTemplateAs: str | None = Field(None, pattern=NAME_RE)


def _tmpl_out(t: AdSlotTemplate) -> dict:
    return {"id": t.id, "name": t.name, "refWidth": t.ref_width, "refHeight": t.ref_height, "slots": json.loads(t.slots_json),
            "createdAt": t.created_at.isoformat() + "Z"}


def _slots_list(smap: dict[int, dict]) -> list[dict]:
    return [{"slot": k, "geometry": v["geometry"], "appearance": v["appearance"]} for k, v in sorted(smap.items())]


@router.get("/frames/{frame_id}/ad-slots")
def get_ad_slots(frame_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    f = svc.frame_or_404(db, frame_id)
    v = svc.current_version(db, f)
    smap = svc.slot_map(db, v.id)
    prev = db.query(FrameVersion).filter(FrameVersion.frame_id == f.id, FrameVersion.version < v.version).order_by(FrameVersion.version.desc()).first()
    return {"frameId": f.id, "arenaId": f.arena_id, "refWidth": v.width, "refHeight": v.height, "window": json.loads(v.window_json),
            "slots": _slots_list(smap), "revision": svc.slots_hash(smap), "mapped": len(smap),
            "previousVersionHasMap": bool(prev and svc.slot_map(db, prev.id)),
            "templates": [_tmpl_out(t) for t in db.query(AdSlotTemplate).filter_by(arena_id=f.arena_id).order_by(AdSlotTemplate.name)]}


def _source_slots(db: Session, f, v: FrameVersion, body: SlotsPut) -> list[dict]:
    """Origem do mapa: 'previous' (versão anterior ou outra moldura da arena), 'template' (modelo da arena) ou 'custom'. Mapas de outra
    resolução são ESCALADOS se a proporção for compatível (±2%); senão pede ajuste."""
    if body.source == "custom":
        return [s.model_dump() for s in body.slots]
    if body.source == "template":
        t = db.get(AdSlotTemplate, body.templateId or "")
        if not t or t.arena_id != f.arena_id:
            raise svc.err(404, "template_not_found", "Modelo de posições não encontrado.")
        slots, ref = json.loads(t.slots_json), (t.ref_width, t.ref_height)
    else:
        if body.fromFrameId:
            other = svc.frame_or_404(db, body.fromFrameId, f.arena_id)
            ov = svc.current_version(db, other)
        else:
            ov = (db.query(FrameVersion).filter(FrameVersion.frame_id == f.id, FrameVersion.version < v.version)
                  .order_by(FrameVersion.version.desc()).first())
        smap = svc.slot_map(db, ov.id) if ov else {}
        if not smap:
            raise svc.err(404, "no_previous_map", "Não há posições mapeadas na moldura anterior.")
        slots, ref = _slots_list(smap), (ov.width, ov.height)
    if ref != (v.width, v.height):
        if abs(ref[0] / ref[1] - v.width / v.height) > 0.02:
            raise svc.err(422, "incompatible_dimensions", f"As proporções são incompatíveis ({ref[0]}×{ref[1]} → {v.width}×{v.height}): ajuste manualmente.")
        slots = [{**s, "geometry": ad_compose.scale_slot(s["geometry"], ref, (v.width, v.height))} for s in slots]
    return slots


@router.put("/frames/{frame_id}/ad-slots")
def put_ad_slots(frame_id: str, body: SlotsPut, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    _rl(a)
    f = svc.frame_or_404(db, frame_id)
    svc.lock_arena(db, f.arena_id)
    v = svc.current_version(db, f)
    cur = svc.slot_map(db, v.id)
    if body.expectedRevision != svc.slots_hash(cur):
        raise svc.err(409, "version_conflict", "O mapa de espaços foi alterado por outra pessoa. Os dados foram recarregados; confirme novamente.",
                      currentRevision=svc.slots_hash(cur))
    window = json.loads(v.window_json)
    clean, seen = [], set()
    for s in _source_slots(db, f, v, body):
        n = s["slot"]
        if n in seen:
            raise svc.err(422, "duplicate_slot", f"O espaço {n} foi informado mais de uma vez.")
        seen.add(n)
        g, ap = ad_compose.validate_slot(s["geometry"], s.get("appearance"), v.width, v.height, window)
        clean.append({"slot": n, "geometry": g, "appearance": ap})
    for i, x in enumerate(clean):
        for y in clean[i + 1:]:
            if ad_compose.slots_overlap(x["geometry"], y["geometry"]):
                raise svc.err(422, "slots_overlap", f"Os espaços {x['slot']} e {y['slot']} se sobrepõem.")
    removed = set(cur) - seen
    in_use = [c for c in db.query(AdCampaign).filter_by(arena_id=f.arena_id).all()
              if c.slot_number in removed and ad_rules.phase(c.start_date, c.end_date, c.enabled, c.draft, ad_rules.today_sp()) in ("active", "scheduled")]
    if in_use:
        raise svc.err(409, "slot_in_use", "Há campanhas ativas ou agendadas em espaços que seriam removidos do mapa.",
                      slots=sorted({c.slot_number for c in in_use}))
    db.query(FrameAdSlot).filter_by(frame_version_id=v.id).delete()
    for x in clean:
        db.add(FrameAdSlot(frame_version_id=v.id, slot_number=x["slot"], geometry_json=ad_compose.canonical(x["geometry"]),
                           appearance_json=ad_compose.canonical(x["appearance"])))
    tmpl = None
    if body.saveTemplateAs:
        name = body.saveTemplateAs.strip()
        if db.query(AdSlotTemplate).filter_by(arena_id=f.arena_id, name=name).first():
            raise svc.err(409, "duplicate_template", "Já existe um modelo com este nome.")
        tmpl = AdSlotTemplate(arena_id=f.arena_id, name=name, ref_width=v.width, ref_height=v.height, slots_json=ad_compose.canonical(clean),
                              created_by=a.user.id)
        db.add(tmpl)
    db.flush()
    audit.record(db, a.user.id, f.arena_id, "platform.ad_slots_save", "frame", f.id, {"slots": sorted(seen), "source": body.source, "template": body.saveTemplateAs})
    db.commit()
    return get_ad_slots(frame_id, a, db)


@router.get("/arenas/{arena_id}/ad-slot-templates")
def list_templates(arena_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    svc.arena_or_404(db, arena_id)
    return [_tmpl_out(t) for t in db.query(AdSlotTemplate).filter_by(arena_id=arena_id).order_by(AdSlotTemplate.name)]


# ================================================================================================ prévia (mesmo compositor da produção)
class PreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    frameId: str = Field(min_length=8, max_length=40)
    courtId: str | None = Field(None, max_length=40)
    day: str | None = None
    draft: dict | None = None                       # {slot, assetId, placement}: campanha em edição (não salva) para ver antes de confirmar
    mode: str = Field("frame", pattern=r"^(frame|full)$")


def preview_png(db: Session, arena_id: str, body: PreviewIn) -> tuple[bytes, dict]:
    f = svc.frame_or_404(db, body.frameId, arena_id)
    v = svc.current_version(db, f)
    court = None
    if body.courtId:
        court = svc.courts_of_arena(db, arena_id, [body.courtId])[0]
    day = _day(body.day, "data") if body.day else ad_rules.today_sp()
    occupied, incompatible = (svc.occupied_slots(db, court, v, day) if court else ([], []))
    if body.draft is not None:
        d = body.draft
        if not isinstance(d, dict) or set(d) - {"slot", "assetId", "placement"} or type(d.get("slot")) is not int or not 1 <= d["slot"] <= 4:
            raise svc.err(422, "invalid_draft", "Campanha em edição inválida.")
        smap = svc.slot_map(db, v.id)
        if d["slot"] not in smap:
            raise svc.err(422, "slot_not_mapped", "Esta moldura ainda não tem o espaço mapeado.")
        asset = svc.asset_or_404(db, d.get("assetId", ""), arena_id)
        occupied = [o for o in occupied if o["slot"] != d["slot"]] + [{"slot": d["slot"], "geometry": smap[d["slot"]]["geometry"],
                                                                         "appearance": smap[d["slot"]]["appearance"], "asset": asset,
                                                                         "placement": ad_compose.validate_placement(d.get("placement") or {})}]
    png = svc.render(db, v, occupied) if occupied else svc._read_png(v.storage_key, v.sha256)
    meta = {"slots": sorted(o["slot"] for o in occupied), "incompatible": incompatible, "baseSha256": v.sha256}
    if body.mode == "full":
        png = svc.full_preview(png, v)
    return png, meta


@router.post("/arenas/{arena_id}/sponsor-campaigns/preview")
def preview_draft(arena_id: str, body: PreviewIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    _rl(a, uploads)
    svc.arena_or_404(db, arena_id)
    png, meta = preview_png(db, arena_id, body)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store", "X-Preview-Meta": json.dumps(meta, separators=(",", ":")),
                                                           "X-Content-Type-Options": "nosniff"})


@router.post("/sponsor-campaigns/{campaign_id}/preview")
def preview_campaign(campaign_id: str, body: PreviewIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    c = svc.campaign_or_404(db, campaign_id)
    png, meta = preview_png(db, c.arena_id, body)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store", "X-Preview-Meta": json.dumps(meta, separators=(",", ":")),
                                                           "X-Content-Type-Options": "nosniff"})
