"""App de Gestão da Arena — Patrocinadores da moldura (interface simplificada). Reaproveita as tabelas `ad_*` e o compositor; não cria outro sistema.

Autorização: SOMENTE `arena_admin` da própria arena (ArenaGate: não-membro => 404, outro papel => 403). Toda referência (quadra, patrocinador,
logo, campanha) é conferida contra a arena da URL; nada cruza arenas. Mapa de espaços, molduras, enquadramento e configurações técnicas NÃO são
expostos nem alterados aqui (Portal DEV). "Publicado" só existe após RECIBO REAL do agente (ad_court_sync).

Portal DEV (global_admin + MFA): logos fixas na arte de molduras já publicadas (ex.: V7) e plano de migração para logos independentes.
"""
import io
import json
from datetime import date

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy.orm import Session

from .. import ad_compose, ad_rules, ad_service as svc, audit, personalization_rules as pr, storage
from ..db import get_db, utcnow
from ..deps import ArenaCtx, ArenaGate, Auth, platform_auth
from ..models import (AdCampaign, AdCampaignCourt, AdFrameFixedLogo, AdSponsor, AdSponsorAsset, Court, Frame)
from ..ratelimit import RateLimiter
from .personalization import court_sync, read_schedule, schedule_courts
from .sponsors import NAME_RE, _courts, _day, _period, save_asset

router = APIRouter(prefix="/api/arena/{arena_id}/ads", tags=["arena-ads"])
portal_router = APIRouter(prefix="/api/platform", tags=["portal-fixed-logos"])
admin = ArenaGate("arena_admin")
writes = RateLimiter(60, 60)
heavy = RateLimiter(30, 60)
SLOTS = (1, 2, 3, 4)
EXPIRING_DAYS = 7
PUB_LABEL = {"published": "Publicado", "waiting": "Aguardando sincronização", "failed": "Falha de sincronização", "scheduled": "Agendado",
             "incompatible": "Espaço indisponível na moldura", "unconfigured": "Sem programação de moldura"}


# ------------------------------------------------------------------------------------------------ utilitários
def _frame_ctx(db: Session, court: Court, today: date) -> dict:
    """Moldura efetiva HOJE da quadra: id/nome, espaços mapeados e logos fixas na arte (somente leitura)."""
    data, rev, error = read_schedule(court)
    out = {"frameId": None, "frameName": None, "mapped": set(), "fixed": {}, "error": error}
    if not data:
        return out
    fid, _ = pr.effective_frame(data, today)
    f = db.get(Frame, fid) if fid else None
    if not f or f.deleted_at or f.arena_id != court.arena_id:
        return out
    v = svc.current_version(db, f)
    out |= {"frameId": f.id, "frameName": f.name, "mapped": set(svc.slot_map(db, v.id)), "fixed": {x.slot_number: x.sponsor_name for x in
            db.query(AdFrameFixedLogo).filter_by(frame_id=f.id)}}
    return out


def _courts_for_ads(db: Session, arena_id: str, court_ids: str) -> list[Court]:
    """'all' ou lista separada por vírgula, SEMPRE restrita às quadras da arena que têm programação de moldura."""
    allowed = {c.id: c for c in schedule_courts(db, arena_id)}
    if not allowed:
        raise svc.err(422, "no_courts", "Nenhuma quadra desta arena está pronta para receber patrocinadores. Fale com a equipe do Replay Agora.")
    if court_ids.strip() == "all":
        return list(allowed.values())
    ids = [x for x in court_ids.split(",") if x]
    if not ids or len(ids) > 64 or len(set(ids)) != len(ids) or any(len(i) > 40 for i in ids):
        raise svc.err(422, "invalid_courts", "Selecione ao menos uma quadra.")
    svc.courts_of_arena(db, arena_id, ids)                       # 404 se alguma não pertencer a ESTA arena
    bad = [i for i in ids if i not in allowed]
    if bad:
        raise svc.err(422, "court_not_ready", "Uma das quadras escolhidas ainda não pode receber patrocinadores.")
    return [allowed[i] for i in ids]


def _check_slot_usable(db: Session, courts: list[Court], slot: int, today: date) -> None:
    for c in courts:
        fc = _frame_ctx(db, c, today)
        if slot in fc["fixed"]:
            raise svc.err(409, "slot_fixed_in_frame", f"O espaço {slot} da quadra {c.label} já mostra “{fc['fixed'][slot]}” fixo na moldura atual. "
                          "A troca é feita pela equipe do Replay Agora (migração para logo independente).")
        if slot not in fc["mapped"]:
            raise svc.err(422, "slot_not_available", f"O espaço {slot} não está disponível na moldura atual da quadra {c.label}. "
                          "A equipe do Replay Agora precisa habilitá-lo.")


def _need_name(name: str | None) -> str:
    n = (name or "").strip()
    import re
    if not re.match(NAME_RE, n):
        raise svc.err(422, "invalid_name", "Informe o nome do patrocinador (2 a 120 caracteres).")
    return n


async def _read_logo(file: UploadFile | None) -> tuple[bytes, dict] | None:
    if file is None or not file.filename:
        return None
    data = await file.read(ad_compose.MAX_LOGO_BYTES + 1)
    if not data:
        return None
    return data, ad_compose.load_logo(data)                       # valida de verdade (PNG/JPEG/WEBP, tamanho, bomba de descompressão…)


def _sponsor_for(db: Session, arena_id: str, name: str, user_id: str, will_have_logo: bool) -> tuple[AdSponsor, bool]:
    s = db.query(AdSponsor).filter(AdSponsor.arena_id == arena_id, AdSponsor.name == name, AdSponsor.deleted_at.is_(None)).first()
    if s:
        if s.status != "active":
            s.status = "active"
        return s, False
    if not will_have_logo:
        raise svc.err(422, "logo_required", "Envie a logo para cadastrar um novo patrocinador.")
    s = AdSponsor(arena_id=arena_id, name=name, notes="", created_by=user_id)
    db.add(s)
    db.flush()
    return s, True


def _latest_asset(db: Session, s: AdSponsor) -> AdSponsorAsset:
    x = db.query(AdSponsorAsset).filter_by(sponsor_id=s.id).order_by(AdSponsorAsset.version.desc()).first()
    if not x:
        raise svc.err(422, "logo_required", "Este patrocinador ainda não tem logo. Envie o arquivo.")
    return x


def _request_sync(db: Session, courts: list[Court]) -> None:
    now = utcnow()
    for c in courts:
        svc.sync_row(db, c).sync_requested_at = now             # o agente confirma com recibo real; isto só pede a próxima consulta


def _publication(db: Session, c: AdCampaign, courts: dict[str, Court], today: date) -> dict:
    ph = ad_rules.phase(c.start_date, c.end_date, c.enabled, c.draft, today)
    ids = svc.campaign_courts(db, c.id)
    if ph == "scheduled":
        return {"state": "scheduled", "label": PUB_LABEL["scheduled"], "courts": {}}
    if ph != "active":
        return {"state": ph, "label": {"expired": "Encerrado", "suspended": "Pausado"}.get(ph, ph), "courts": {}}
    per, worst = {}, "published"
    rank = {"published": 0, "waiting": 1, "incompatible": 2, "unconfigured": 2, "failed": 3}
    for cid in ids:
        court = courts.get(cid)
        if not court:
            per[cid] = "unconfigured"
        else:
            st = court_sync(db, court)
            state = {"synced": "published", "failed": "failed", "unconfigured": "unconfigured"}.get(st["state"], "waiting")
            if state == "published" and not (st.get("expected") or {}).get("hasAds"):
                state = "incompatible"                           # recibo bate, mas a moldura efetiva não contém esta publicidade
            per[cid] = state
        if rank[per[cid]] > rank[worst]:
            worst = per[cid]
    return {"state": worst, "label": PUB_LABEL[worst], "courts": per}


def _entry(db: Session, c: AdCampaign, courts: dict[str, Court], today: date, arena_id: str) -> dict:
    sp = db.get(AdSponsor, c.sponsor_id)
    d = svc.campaign_out(db, c, today)
    left = (c.end_date - today).days if c.end_date else None
    pub = _publication(db, c, courts, today)
    return {"id": c.id, "revision": c.revision, "slot": c.slot_number, "sponsor": {"id": sp.id, "name": sp.name},
            "logoUrl": f"/api/arena/{arena_id}/ads/campaigns/{c.id}/logo", "courtIds": d["courtIds"],
            "courts": [{"id": i, "label": courts[i].label} for i in d["courtIds"] if i in courts], "start": d["start"], "end": d["end"],
            "noEnd": c.end_date is None, "phase": d["phase"], "daysLeft": left, "expiringSoon": left is not None and 0 <= left <= EXPIRING_DAYS,
            "publication": pub}


# ------------------------------------------------------------------------------------------------ visão geral (4 espaços)
@router.get("/overview")
def overview(g: ArenaCtx = Depends(admin), db: Session = Depends(get_db)):
    arena, today = g.arena, ad_rules.today_sp()
    sched = schedule_courts(db, arena.id)
    courts = {c.id: c for c in sched}
    ctxs = {c.id: _frame_ctx(db, c, today) for c in sched}
    camps = [c for c in db.query(AdCampaign).filter_by(arena_id=arena.id, draft=False).order_by(AdCampaign.start_date).all()
             if ad_rules.phase(c.start_date, c.end_date, c.enabled, c.draft, today) in ("active", "scheduled")]
    entries = [_entry(db, c, courts, today, arena.id) for c in camps]
    slots = []
    for n in SLOTS:
        mine = [e for e in entries if e["slot"] == n]
        cur = next((e for e in mine if e["phase"] == "active"), None)
        nxt = next((e for e in mine if e["phase"] == "scheduled"), None)
        mapped = [i for i, x in ctxs.items() if n in x["mapped"] and n not in x["fixed"]]
        fixed = {courts[i].label: x["fixed"][n] for i, x in ctxs.items() if n in x["fixed"]}
        if cur:
            state = cur["publication"]["state"]
        elif fixed and len(fixed) == len(ctxs):
            state = "fixed"
        elif not mapped:
            state = "unmapped"
        else:
            state = "available"
        slots.append({"slot": n, "state": state, "label": {"available": "Disponível", "fixed": "Fixo na moldura", "unmapped": "Indisponível nesta moldura"}.get(state, PUB_LABEL.get(state, state)),
                      "current": cur, "next": nxt, "campaigns": mine, "availableCourtIds": mapped, "fixed": fixed})
    return {"arena": {"id": arena.id, "name": arena.name}, "today": today.isoformat(), "canEdit": True,
            "courts": [{"id": c.id, "label": c.label, "frameName": ctxs[c.id]["frameName"]} for c in sched],
            "unsupportedCourts": [{"id": c.id, "label": c.label} for c in svc.courts_of_arena(db, arena.id) if c.status == "active" and c not in sched],
            "slots": slots, "expiringSoonDays": EXPIRING_DAYS}


# ------------------------------------------------------------------------------------------------ logo (somente da própria arena)
@router.get("/campaigns/{campaign_id}/logo")
def campaign_logo(campaign_id: str, g: ArenaCtx = Depends(admin), db: Session = Depends(get_db)):
    c = svc.campaign_or_404(db, campaign_id, g.arena.id)
    a = db.get(AdSponsorAsset, c.sponsor_asset_id)
    return Response(svc._read_png(a.norm_storage_key, a.norm_sha256), media_type="image/png",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline"})


@router.get("/sponsors")
def known_sponsors(g: ArenaCtx = Depends(admin), db: Session = Depends(get_db)):
    """Patrocinadores já cadastrados na arena (para reutilizar a logo ao renovar/trocar)."""
    out = []
    for s in db.query(AdSponsor).filter(AdSponsor.arena_id == g.arena.id, AdSponsor.deleted_at.is_(None), AdSponsor.status == "active").order_by(AdSponsor.name):
        a = db.query(AdSponsorAsset).filter_by(sponsor_id=s.id).order_by(AdSponsorAsset.version.desc()).first()
        if a:
            out.append({"id": s.id, "name": s.name, "assetId": a.id})
    return out


# ------------------------------------------------------------------------------------------------ prévia automática
def _logo_png(db: Session, arena_id: str, sponsor_id: str | None, logo) -> bytes:
    if logo:
        return logo[1]["norm_png"]
    s = svc.sponsor_or_404(db, sponsor_id, arena_id) if sponsor_id else None
    if not s:
        raise svc.err(422, "logo_required", "Envie a logo para ver a prévia.")
    a = _latest_asset(db, s)
    return svc._read_png(a.norm_storage_key, a.norm_sha256)


@router.post("/preview")
async def preview(slot: StrictInt = Form(..., ge=1, le=4), courtId: str = Form(..., max_length=40), day: str | None = Form(None, max_length=10),
                  sponsorId: str | None = Form(None, max_length=40), file: UploadFile | None = File(None), editing: str | None = Form(None, max_length=40),
                  g: ArenaCtx = Depends(admin), db: Session = Depends(get_db)):
    """Prévia da moldura efetiva da quadra com a logo no espaço, pelo MESMO compositor da produção. Não grava nada."""
    heavy.check(g.user.id)
    court = svc.courts_of_arena(db, g.arena.id, [courtId])[0]
    if court not in schedule_courts(db, g.arena.id):
        raise svc.err(422, "court_not_ready", "Esta quadra ainda não pode receber patrocinadores.")
    d = _day(day, "data") if day else ad_rules.today_sp()
    fc = _frame_ctx(db, court, d)
    if not fc["frameId"]:
        raise svc.err(422, "no_frame", "A quadra não tem moldura efetiva nesta data.")
    f = svc.frame_or_404(db, fc["frameId"], g.arena.id)
    v = svc.current_version(db, f)
    if slot in fc["fixed"] or slot not in fc["mapped"]:
        raise svc.err(422, "slot_not_available", "Este espaço não está disponível na moldura desta quadra.")
    logo = await _read_logo(file)
    png_logo = _logo_png(db, g.arena.id, sponsorId, logo)
    smap = svc.slot_map(db, v.id)
    occ, _ = svc.occupied_slots(db, court, v, d)
    slots = [{"slot": o["slot"], "geometry": o["geometry"], "appearance": o["appearance"], "placement": o["placement"],
              "logo_png": svc._read_png(o["asset"].norm_storage_key, o["asset"].norm_sha256)} for o in occ if o["slot"] != slot and o.get("campaign_id") != editing]
    slots.append({"slot": slot, "geometry": smap[slot]["geometry"], "appearance": smap[slot]["appearance"], "placement": ad_compose.default_placement(), "logo_png": png_logo})
    out = ad_compose.compose_frame(svc._read_png(v.storage_key, v.sha256), slots, json.loads(v.window_json))
    im = Image.open(io.BytesIO(out)).convert("RGBA")
    im.thumbnail((540, 960), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


# ------------------------------------------------------------------------------------------------ salvar e publicar (criar / trocar / renovar / remover)
async def _save(g: ArenaCtx, db: Session, *, slot: int, name: str | None, file, court_ids: str, start: str, end: str | None, no_end: bool,
                campaign: AdCampaign | None, expected_revision: int | None) -> dict:
    writes.check(g.user.id)
    today = ad_rules.today_sp()
    logo = await _read_logo(file)
    courts = _courts_for_ads(db, g.arena.id, court_ids)
    s, e = _period(start, end, no_end)
    if e is not None and e < today:
        raise svc.err(422, "invalid_date", "A data final já passou.")
    nm = _need_name(name)
    svc.lock_arena(db, g.arena.id)
    if campaign is not None:
        db.refresh(campaign)
        if campaign.revision != expected_revision:
            raise svc.err(409, "version_conflict", "Este patrocínio foi alterado por outra pessoa. Recarregue e confirme novamente.", currentRevision=campaign.revision)
    _check_slot_usable(db, courts, slot, today)                    # o espaço precisa existir (e estar livre de logo fixa) na moldura de hoje; o mapa é do Portal DEV
    sponsor_row = db.query(AdSponsor).filter(AdSponsor.arena_id == g.arena.id, AdSponsor.name == nm, AdSponsor.deleted_at.is_(None)).first()
    if not sponsor_row and not logo:
        raise svc.err(422, "logo_required", "Envie a logo para cadastrar um novo patrocinador.")
    if sponsor_row and not logo and not db.query(AdSponsorAsset).filter_by(sponsor_id=sponsor_row.id).first():
        raise svc.err(422, "logo_required", "Este patrocinador ainda não tem logo. Envie o arquivo.")
    new = {"id": campaign.id if campaign else None, "slot": slot, "courts": {c.id for c in courts}, "start": s, "end": e, "enabled": True, "draft": False}
    svc.assert_no_conflict(db, g.arena.id, new)                    # tudo validado ANTES de gravar qualquer arquivo
    sp, created = _sponsor_for(db, g.arena.id, nm, g.user.id, bool(logo))
    asset = save_asset(db, sp, logo[0], logo[1], g.user.id, "arena.ad_asset_upload") if logo else _latest_asset(db, sp)
    placement = json.dumps(ad_compose.default_placement(), sort_keys=True)
    if campaign is None:
        c = AdCampaign(arena_id=g.arena.id, sponsor_id=sp.id, sponsor_asset_id=asset.id, slot_number=slot, start_date=s, end_date=e, enabled=True, draft=False,
                       placement_json=placement, notes="", created_by=g.user.id)
        db.add(c)
        db.flush()
        action = "arena.ad_publish"
    else:
        c = campaign
        old = {"sponsor": c.sponsor_id, "slot": c.slot_number, "start": c.start_date.isoformat(), "end": c.end_date.isoformat() if c.end_date else None}
        c.sponsor_id, c.sponsor_asset_id, c.slot_number, c.start_date, c.end_date, c.enabled, c.draft = sp.id, asset.id, slot, s, e, True, False
        c.placement_json = placement
        db.query(AdCampaignCourt).filter_by(campaign_id=c.id).delete()
        svc.touch(db, c)
        action = "arena.ad_update"
    for ct in courts:
        db.add(AdCampaignCourt(campaign_id=c.id, court_id=ct.id))
    db.flush()
    _request_sync(db, courts)
    audit.record(db, g.user.id, g.arena.id, action, "ad_campaign", c.id, {"sponsorId": sp.id, "newSponsor": created, "assetId": asset.id, "slot": slot,
                                                                         "courts": sorted(new["courts"]), "start": s.isoformat(), "end": e.isoformat() if e else None})
    db.commit()
    return _entry(db, c, {x.id: x for x in schedule_courts(db, g.arena.id)}, today, g.arena.id)


@router.post("/slots/{slot}/publish", status_code=201)
async def publish(slot: int, sponsorName: str = Form(...), courtIds: str = Form("all", max_length=1200), start: str = Form(..., max_length=10),
                  end: str | None = Form(None, max_length=10), noEnd: bool = Form(False), file: UploadFile | None = File(None),
                  g: ArenaCtx = Depends(admin), db: Session = Depends(get_db)):
    """Formulário único: nome + logo + quadras + período => salva e publica. A confirmação de publicação só vem do recibo do agente."""
    if slot not in SLOTS:
        raise svc.err(404, "not_found", "Espaço inexistente.")
    return await _save(g, db, slot=slot, name=sponsorName, file=file, court_ids=courtIds, start=start, end=end, no_end=noEnd, campaign=None, expected_revision=None)


@router.put("/campaigns/{campaign_id}")
async def replace(campaign_id: str, expectedRevision: int = Form(...), sponsorName: str = Form(...), courtIds: str = Form("all", max_length=1200),
                  start: str = Form(..., max_length=10), end: str | None = Form(None, max_length=10), noEnd: bool = Form(False), file: UploadFile | None = File(None),
                  g: ArenaCtx = Depends(admin), db: Session = Depends(get_db)):
    """Trocar patrocinador/logo, quadras ou período do MESMO espaço (a campanha é atualizada; o histórico fica na auditoria)."""
    c = svc.campaign_or_404(db, campaign_id, g.arena.id)
    return await _save(g, db, slot=c.slot_number, name=sponsorName, file=file, court_ids=courtIds, start=start, end=end, no_end=noEnd, campaign=c, expected_revision=expectedRevision)


class RenewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedRevision: StrictInt
    end: str | None = None
    noEnd: StrictBool = False


@router.post("/campaigns/{campaign_id}/renew")
def renew(campaign_id: str, body: RenewIn, g: ArenaCtx = Depends(admin), db: Session = Depends(get_db)):
    writes.check(g.user.id)
    c = svc.campaign_or_404(db, campaign_id, g.arena.id)
    svc.lock_arena(db, g.arena.id)
    db.refresh(c)
    if c.revision != body.expectedRevision:
        raise svc.err(409, "version_conflict", "Este patrocínio foi alterado por outra pessoa. Recarregue e confirme novamente.", currentRevision=c.revision)
    if not body.noEnd and not body.end:
        raise svc.err(422, "invalid_date", "Informe o novo encerramento ou marque 'sem prazo'.")
    end = None if body.noEnd else _day(body.end, "encerramento")
    today = ad_rules.today_sp()
    start = c.start_date
    if end is not None and end < today:
        raise svc.err(422, "invalid_date", "A data final já passou.")
    try:
        ad_rules.validate_period(start, end)
    except ValueError as exc:
        raise svc.err(422, "invalid_date", str(exc)) from None
    ids = set(svc.campaign_courts(db, c.id))
    svc.assert_no_conflict(db, g.arena.id, {"id": c.id, "slot": c.slot_number, "courts": ids, "start": start, "end": end, "enabled": True, "draft": False})
    c.end_date, c.enabled, c.draft = end, True, False
    svc.touch(db, c)
    courts = [x for x in schedule_courts(db, g.arena.id) if x.id in ids]
    _request_sync(db, courts)
    audit.record(db, g.user.id, g.arena.id, "arena.ad_renew", "ad_campaign", c.id, {"end": end.isoformat() if end else None, "revision": c.revision})
    db.commit()
    return _entry(db, c, {x.id: x for x in schedule_courts(db, g.arena.id)}, today, g.arena.id)


@router.delete("/campaigns/{campaign_id}")
def remove(campaign_id: str, expectedRevision: int = Query(...), g: ArenaCtx = Depends(admin), db: Session = Depends(get_db)):
    """Remove o patrocínio: o espaço volta a ficar disponível. Patrocinador e logo permanecem cadastrados (logos independentes)."""
    writes.check(g.user.id)
    c = svc.campaign_or_404(db, campaign_id, g.arena.id)
    svc.lock_arena(db, g.arena.id)
    db.refresh(c)
    if c.revision != expectedRevision:
        raise svc.err(409, "version_conflict", "Este patrocínio foi alterado por outra pessoa. Recarregue e confirme novamente.", currentRevision=c.revision)
    ids = set(svc.campaign_courts(db, c.id))
    courts = [x for x in schedule_courts(db, g.arena.id) if x.id in ids]
    info = {"sponsorId": c.sponsor_id, "slot": c.slot_number, "courts": sorted(ids)}
    db.query(AdCampaignCourt).filter_by(campaign_id=c.id).delete()
    db.delete(c)
    db.flush()
    _request_sync(db, courts)
    audit.record(db, g.user.id, g.arena.id, "arena.ad_remove", "ad_campaign", campaign_id, info)
    db.commit()
    return {"ok": True}


# ================================================================================================ Portal DEV: logos fixas e migração
class FixedLogoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slot: StrictInt = Field(ge=1, le=4)
    sponsorName: str = Field(pattern=NAME_RE)
    note: str = Field("", max_length=300)


class FixedLogosPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    logos: list[FixedLogoIn] = Field(max_length=4)


def _frame_or_404(db: Session, frame_id: str) -> Frame:
    f = db.get(Frame, frame_id)
    if not f or f.deleted_at:
        raise svc.err(404, "not_found", "Moldura não encontrada.")
    return f


@portal_router.get("/frames/{frame_id}/fixed-logos")
def get_fixed(frame_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    f = _frame_or_404(db, frame_id)
    return [{"slot": x.slot_number, "sponsorName": x.sponsor_name, "note": x.note} for x in db.query(AdFrameFixedLogo).filter_by(frame_id=f.id).order_by(AdFrameFixedLogo.slot_number)]


@portal_router.put("/frames/{frame_id}/fixed-logos")
def put_fixed(frame_id: str, body: FixedLogosPut, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    """Registra quais logos já estão desenhadas na ARTE desta moldura (não altera a imagem, o enquadramento nem o mapa de espaços)."""
    writes.check(a.user.id)
    f = _frame_or_404(db, frame_id)
    slots = [x.slot for x in body.logos]
    if len(set(slots)) != len(slots):
        raise svc.err(422, "duplicate_slot", "Um espaço aparece mais de uma vez.")
    svc.lock_arena(db, f.arena_id)
    db.query(AdFrameFixedLogo).filter_by(frame_id=f.id).delete()
    for x in body.logos:
        db.add(AdFrameFixedLogo(arena_id=f.arena_id, frame_id=f.id, slot_number=x.slot, sponsor_name=x.sponsorName.strip(), note=x.note.strip(), created_by=a.user.id))
    audit.record(db, a.user.id, f.arena_id, "platform.ad_fixed_logos_set", "frame", f.id, {"logos": [{"slot": x.slot, "name": x.sponsorName} for x in body.logos]})
    db.commit()
    return get_fixed(frame_id, a, db)


@portal_router.get("/frames/{frame_id}/fixed-logos/migration-plan")
def migration_plan(frame_id: str, toFrameId: str = Query(..., max_length=40), a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    """SOMENTE LEITURA. Para cada logo fixa da moldura atual: o que falta para virar logo independente na moldura de destino sem duplicar.
    Nada é aplicado: a troca é decisão humana, feita de uma só vez (moldura de destino + campanhas) numa janela combinada."""
    src, dst = _frame_or_404(db, frame_id), _frame_or_404(db, toFrameId)
    if src.arena_id != dst.arena_id or src.id == dst.id:
        raise svc.err(422, "invalid_target", "A moldura de destino precisa ser outra moldura da mesma arena.")
    dv = svc.current_version(db, dst)
    dmap = svc.slot_map(db, dv.id)
    dfixed = {x.slot_number: x.sponsor_name for x in db.query(AdFrameFixedLogo).filter_by(frame_id=dst.id)}
    items, ready = [], True
    for x in db.query(AdFrameFixedLogo).filter_by(frame_id=src.id).order_by(AdFrameFixedLogo.slot_number):
        sp = db.query(AdSponsor).filter(AdSponsor.arena_id == src.arena_id, AdSponsor.name == x.sponsor_name, AdSponsor.deleted_at.is_(None)).first()
        has_logo = bool(sp and db.query(AdSponsorAsset).filter_by(sponsor_id=sp.id).first())
        mapped, clear = x.slot_number in dmap, x.slot_number not in dfixed
        todo = []
        if not mapped:
            todo.append("Mapear este espaço na moldura de destino (Portal DEV → Molduras → Espaços).")
        if not clear:
            todo.append(f"A moldura de destino ainda tem “{dfixed[x.slot_number]}” fixo neste espaço: use uma arte com o espaço vazio para não duplicar.")
        if not has_logo:
            todo.append("Cadastrar o patrocinador e enviar a logo independente (original em alta resolução).")
        todo.append("Criar o patrocínio (sem prazo ou com o prazo do contrato) e aplicar a moldura de destino ao mesmo tempo.")
        ready = ready and mapped and clear
        items.append({"slot": x.slot_number, "sponsorName": x.sponsor_name, "targetSlotMapped": mapped, "targetSlotClear": clear,
                      "sponsorRegistered": bool(sp), "logoRegistered": has_logo, "todo": todo})
    return {"from": {"id": src.id, "name": src.name}, "to": {"id": dst.id, "name": dst.name}, "items": items, "readyToSwitch": bool(items) and ready,
            "order": ["1. Arte nova (sem logos nos espaços) importada e com os 4 espaços mapeados.", "2. Patrocinadores e logos independentes cadastrados.",
                      "3. Em uma única operação: aplicar a moldura nova e publicar os patrocínios (sem janela com logo duplicada ou ausente).",
                      "4. Conferir o recibo real do agente por quadra.", "5. Manter a moldura anterior arquivada para rollback."],
            "rollback": "Reaplicar a moldura anterior (as logos fixas voltam) e suspender/remover os patrocínios criados.",
            "changesNothing": True}
