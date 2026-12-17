"""Camada de serviço da publicidade por camada: isolamento por arena, travas, composição com cache por conteúdo e estado de sincronização.

Tudo que toca o banco/arquivos fica aqui; as regras puras estão em ad_rules.py e a composição de pixels em ad_compose.py.
Nunca escreve na moldura-base nem cria versões manuais de moldura: a imagem derivada tem id próprio (AdDerivedFrame).
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import ad_compose, ad_rules, storage
from .db import utcnow
from .models import (AdArenaState, AdCampaign, AdCampaignCourt, AdCourtSync, AdDerivedFrame, AdSponsor, AdSponsorAsset, Arena, Court,
                     Frame, FrameAdSlot, FrameVersion)

MAX_VARIANTS = 12
SYNC_FRESH_S = 150


def err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, **extra})


# ------------------------------------------------------------------------------------------------ travas e escopo
def lock_arena(db: Session, arena_id: str) -> int:
    """Serializa escritas de publicidade da arena: o UPDATE adquire a trava de escrita do banco ANTES das verificações seguintes."""
    for _ in range(2):
        n = (db.query(AdArenaState).filter_by(arena_id=arena_id)
             .update({"revision": AdArenaState.revision + 1, "updated_at": utcnow()}, synchronize_session=False))
        if n:
            return db.query(AdArenaState.revision).filter_by(arena_id=arena_id).scalar()
        try:
            db.add(AdArenaState(arena_id=arena_id, revision=0, updated_at=utcnow()))
            db.flush()
        except IntegrityError:
            db.rollback()
    raise err(409, "busy", "Outra alteração está em andamento. Tente novamente.")


def arena_or_404(db: Session, arena_id: str) -> Arena:
    a = db.get(Arena, arena_id)
    if not a:
        raise err(404, "arena_not_found", "Arena não encontrada.")
    return a


def sponsor_or_404(db: Session, sponsor_id: str, arena_id: str | None = None) -> AdSponsor:
    s = db.get(AdSponsor, sponsor_id)
    if not s or s.deleted_at or (arena_id and s.arena_id != arena_id):
        raise err(404, "sponsor_not_found", "Patrocinador não encontrado.")
    return s


def campaign_or_404(db: Session, campaign_id: str, arena_id: str | None = None) -> AdCampaign:
    c = db.get(AdCampaign, campaign_id)
    if not c or (arena_id and c.arena_id != arena_id):
        raise err(404, "campaign_not_found", "Campanha não encontrada.")
    return c


def asset_or_404(db: Session, asset_id: str, arena_id: str | None = None) -> AdSponsorAsset:
    a = db.get(AdSponsorAsset, asset_id)
    if not a or (arena_id and a.arena_id != arena_id):
        raise err(404, "asset_not_found", "Logo não encontrada.")
    return a


def courts_of_arena(db: Session, arena_id: str, court_ids: list[str] | None = None) -> list[Court]:
    q = db.query(Court).filter(Court.arena_id == arena_id).order_by(Court.number)
    rows = q.all()
    if court_ids is None:
        return rows
    wanted = list(dict.fromkeys(court_ids))
    by_id = {c.id: c for c in rows}
    if not wanted or any(i not in by_id for i in wanted):
        raise err(404, "court_not_found", "Quadra não encontrada nesta arena.")
    return [by_id[i] for i in wanted]


def frame_or_404(db: Session, frame_id: str, arena_id: str | None = None) -> Frame:
    f = db.get(Frame, frame_id)
    if not f or f.deleted_at or (arena_id and f.arena_id != arena_id):
        raise err(404, "frame_not_found", "Moldura não encontrada.")
    return f


def current_version(db: Session, f: Frame) -> FrameVersion:
    v = db.get(FrameVersion, f.current_version_id) if f.current_version_id else None
    if not v or v.arena_id != f.arena_id or v.frame_id != f.id:
        raise err(409, "frame_version_missing", "A moldura não possui versão válida.")
    return v


# ------------------------------------------------------------------------------------------------ campanhas
def campaign_courts(db: Session, campaign_id: str) -> list[str]:
    return [r[0] for r in db.query(AdCampaignCourt.court_id).filter_by(campaign_id=campaign_id).all()]


def rule_dicts(db: Session, arena_id: str) -> list[dict]:
    out = []
    for c in db.query(AdCampaign).filter_by(arena_id=arena_id).all():
        out.append({"id": c.id, "slot": c.slot_number, "courts": set(campaign_courts(db, c.id)), "start": c.start_date, "end": c.end_date,
                    "enabled": c.enabled, "draft": c.draft})
    return out


def assert_no_conflict(db: Session, arena_id: str, new: dict) -> None:
    clash = ad_rules.conflicts(new, rule_dicts(db, arena_id))
    if clash:
        names = []
        for e in clash:
            c = db.get(AdCampaign, e["id"])
            sp = db.get(AdSponsor, c.sponsor_id)
            names.append(f"{sp.name} (espaço {e['slot']}, {e['start'].isoformat()} a {e['end'].isoformat() if e['end'] else 'sem prazo'})")
        raise err(409, "slot_conflict", "O espaço já está ocupado nesse período e quadras: " + "; ".join(names),
                  conflicts=[{"campaignId": e["id"], "slot": e["slot"], "start": e["start"].isoformat(),
                              "end": e["end"].isoformat() if e["end"] else None} for e in clash])


def campaign_out(db: Session, c: AdCampaign, today: date | None = None) -> dict:
    today = today or ad_rules.today_sp()
    sp = db.get(AdSponsor, c.sponsor_id)
    asset = db.get(AdSponsorAsset, c.sponsor_asset_id)
    return {"id": c.id, "arenaId": c.arena_id, "sponsor": {"id": sp.id, "name": sp.name, "status": sp.status}, "assetId": c.sponsor_asset_id,
            "assetVersion": asset.version if asset else None, "slot": c.slot_number, "courtIds": sorted(campaign_courts(db, c.id)),
            "start": c.start_date.isoformat(), "end": c.end_date.isoformat() if c.end_date else None, "enabled": c.enabled, "draft": c.draft,
            "phase": ad_rules.phase(c.start_date, c.end_date, c.enabled, c.draft, today), "placement": json.loads(c.placement_json or "{}"),
            "revision": c.revision, "notes": c.notes, "createdAt": c.created_at.isoformat() + "Z", "updatedAt": c.updated_at.isoformat() + "Z"}


def touch(db: Session, c: AdCampaign) -> None:
    c.revision += 1
    c.updated_at = utcnow()


# ------------------------------------------------------------------------------------------------ mapa de espaços
def slot_map(db: Session, version_id: str) -> dict[int, dict]:
    return {s.slot_number: {"geometry": json.loads(s.geometry_json), "appearance": json.loads(s.appearance_json), "id": s.id}
            for s in db.query(FrameAdSlot).filter_by(frame_version_id=version_id)}


def slots_hash(smap: dict[int, dict]) -> str:
    return hashlib.sha256(ad_compose.canonical({k: {"g": v["geometry"], "a": v["appearance"]} for k, v in sorted(smap.items())}).encode()).hexdigest()


# ------------------------------------------------------------------------------------------------ composição com cache por conteúdo
def active_campaigns_for_court(db: Session, court: Court, day: date) -> list[AdCampaign]:
    rows = (db.query(AdCampaign).join(AdCampaignCourt, AdCampaignCourt.campaign_id == AdCampaign.id)
            .filter(AdCampaign.arena_id == court.arena_id, AdCampaignCourt.court_id == court.id).order_by(AdCampaign.slot_number, AdCampaign.id).all())
    return [c for c in rows if ad_rules.is_active(c.start_date, c.end_date, c.enabled, c.draft, day)]


def occupied_slots(db: Session, court: Court, version: FrameVersion, day: date) -> tuple[list[dict], list[dict]]:
    """(espaços ocupados com insumos de composição, incompatibilidades). Uma campanha num espaço sem mapa NÃO é desenhada em
    coordenada arbitrária: vira incompatibilidade."""
    smap = slot_map(db, version.id)
    occupied, incompatible, seen = [], [], set()
    for c in active_campaigns_for_court(db, court, day):
        if c.slot_number in seen:
            continue                                                  # invariante de conflito violada por dados antigos: ignora a duplicata
        seen.add(c.slot_number)
        if c.slot_number not in smap:
            incompatible.append({"campaignId": c.id, "slot": c.slot_number, "reason": "a moldura não possui este espaço mapeado"})
            continue
        asset = db.get(AdSponsorAsset, c.sponsor_asset_id)
        occupied.append({"slot": c.slot_number, "geometry": smap[c.slot_number]["geometry"], "appearance": smap[c.slot_number]["appearance"],
                         "campaign_id": c.id, "campaign_revision": c.revision, "logo_sha256": asset.norm_sha256, "asset": asset,
                         "placement": ad_compose.validate_placement(json.loads(c.placement_json or "{}"))})
    return occupied, incompatible


def _read_png(key: str, sha: str | None = None) -> bytes:
    try:
        data = storage.path_for(key).read_bytes()
    except (OSError, ValueError):
        raise err(409, "storage_missing", "Arquivo de imagem indisponível no armazenamento.") from None
    if sha and hashlib.sha256(data).hexdigest() != sha:
        raise err(409, "integrity", "Integridade do arquivo comprometida (SHA-256 divergente).")
    return data


def render(db: Session, version: FrameVersion, occupied: list[dict]) -> bytes:
    base = _read_png(version.storage_key, version.sha256)
    window = json.loads(version.window_json)
    slots = [{"slot": o["slot"], "geometry": o["geometry"], "appearance": o["appearance"], "placement": o["placement"],
              "logo_png": _read_png(o["asset"].norm_storage_key, o["asset"].norm_sha256)} for o in occupied]
    return ad_compose.compose_frame(base, slots, window)


def derived_for(db: Session, court: Court, version: FrameVersion, day: date) -> dict | None:
    """Moldura derivada (base + campanhas vigentes em `day`) para a quadra; None quando não há campanha aplicável (usa-se a base)."""
    occupied, incompatible = occupied_slots(db, court, version, day)
    if not occupied:
        return None
    key = ad_compose.cache_key(version.sha256, court.id, [{k: o[k] for k in ("slot", "geometry", "appearance", "campaign_id", "campaign_revision",
                                                                           "logo_sha256", "placement")} for o in occupied])
    row = db.query(AdDerivedFrame).filter_by(cache_key=key).first()
    if row:
        try:
            _read_png(row.storage_key, row.sha256)                       # autocorreção: arquivo sumiu/foi adulterado => recompõe
            return derived_out(row)
        except HTTPException:
            storage.delete(row.storage_key)
            db.delete(row)
            db.flush()
    png = render(db, version, occupied)
    sha = hashlib.sha256(png).hexdigest()
    skey = storage.make_key(court.arena_id, "adframes", f"{key[:40]}.png")
    storage.ensure_parent(skey).write_bytes(png)
    inputs = {"compositor": ad_compose.COMPOSITOR_VERSION, "baseSha256": version.sha256, "courtId": court.id,
              "campaigns": [{"id": o["campaign_id"], "revision": o["campaign_revision"], "slot": o["slot"]} for o in occupied]}
    row = AdDerivedFrame(arena_id=court.arena_id, frame_version_id=version.id, cache_key=key, storage_key=skey, sha256=sha, bytes=len(png),
                         width=version.width, height=version.height, compositor_version=ad_compose.COMPOSITOR_VERSION,
                         inputs_json=json.dumps(inputs, sort_keys=True))
    db.add(row)
    db.flush()
    return derived_out(row)


def derived_out(r: AdDerivedFrame) -> dict:
    return {"id": r.id, "sha256": r.sha256, "bytes": r.bytes, "width": r.width, "height": r.height, "cacheKey": r.cache_key}


def variants_for(db: Session, court: Court, version: FrameVersion, today: date, horizon: int = 14) -> dict:
    """Variantes por faixa de datas para o agente, com `validUntil`: o agente escolhe pela data LOCAL e, passado `validUntil` sem novo
    manifesto, volta à moldura-base (nada vigente fica ativo indefinidamente sem a central)."""
    camps = [r for r in rule_dicts(db, court.arena_id) if court.id in r["courts"]]
    segs = ad_rules.timeline(camps, today, horizon)
    variants, incompatible = [], []
    for seg in segs:
        if not seg["ids"]:
            continue
        d = derived_for(db, court, version, seg["from"])
        _, inc = occupied_slots(db, court, version, seg["from"])
        incompatible += [i for i in inc if i not in incompatible]
        if d:
            variants.append({"from": seg["from"].isoformat(), "to": seg["to"].isoformat(), "versionId": d["id"], "sha256": d["sha256"],
                             "bytes": d["bytes"]})
    if len(variants) > MAX_VARIANTS:
        variants = variants[:MAX_VARIANTS]
    valid_until = (today + timedelta(days=min(horizon, ad_rules.MAX_HORIZON_DAYS) - 1)).isoformat()
    return {"state": "incompatible" if incompatible and not variants else "ok", "validUntil": valid_until, "variants": variants,
            "incompatible": incompatible}


# ------------------------------------------------------------------------------------------------ sincronização por recibo
def sync_row(db: Session, court: Court) -> AdCourtSync:
    r = db.get(AdCourtSync, court.id)
    if not r:
        r = AdCourtSync(court_id=court.id, arena_id=court.arena_id)
        db.add(r)
        db.flush()
    return r


def sync_state(row: AdCourtSync | None, expected: dict | None, now: datetime | None = None) -> dict:
    """published | waiting | synced | failed | unconfigured. `expected` = {revision, versionId, sha256} do que a central entregaria agora."""
    now = now or utcnow()
    base = {"lastFetchAt": row.last_fetch_at.isoformat() + "Z" if row and row.last_fetch_at else None,
            "lastSyncAt": row.receipt_at.isoformat() + "Z" if row and row.receipt_at and row.receipt_ok else None,
            "syncRequestedAt": row.sync_requested_at.isoformat() + "Z" if row and row.sync_requested_at else None, "error": None}
    if expected is None:
        return {**base, "state": "unconfigured"}
    if row and row.receipt_at:
        match = (row.receipt_revision == expected["revision"] and row.receipt_version_id == expected["versionId"]
                 and row.receipt_frame_sha256 == expected["sha256"])
        if match and row.receipt_ok:
            if row.sync_requested_at and row.sync_requested_at > row.receipt_at:
                return {**base, "state": "waiting"}
            return {**base, "state": "synced"}
        if match and not row.receipt_ok:
            return {**base, "state": "failed", "error": row.receipt_error or "falha ao aplicar"}
    if row and (row.last_fetch_at or row.sync_requested_at):
        return {**base, "state": "waiting"}
    return {**base, "state": "published"}


# ------------------------------------------------------------------------------------------------ prévia "completa" (vídeo de teste sintético sob a moldura)
def full_preview(png: bytes, version: FrameVersion, size: tuple[int, int] = (1080, 1920)) -> bytes:
    """1 quadro gerado pelo FFmpeg com a MESMA geometria/filtros da exportação (framing.py), usando a moldura (derivada) informada."""
    import subprocess
    import tempfile
    from pathlib import Path

    from . import framing
    from .config import settings

    layout = framing.validate_layout(json.loads(version.layout_json))
    window = framing.validate_window(json.loads(version.window_json), version.width, version.height)
    W, H = size
    vw, vh = 1280, 720
    geom = framing.compute(layout, W, H, version.width, version.height, window)
    vid = framing.video_geometry(geom["window"], vw, vh, layout)
    flt = ";".join(framing.build_filters(geom, vid, layout))
    with tempfile.TemporaryDirectory(dir=storage.root()) as tmp:
        src, out = Path(tmp) / "frame.png", Path(tmp) / "preview.png"
        src.write_bytes(png)
        cmd = [settings.ffmpeg_bin, "-y", "-v", "error", "-nostdin", "-f", "lavfi", "-i", f"testsrc2=size={vw}x{vh}:rate=25", "-loop", "1",
               "-framerate", "25", "-i", str(src), "-filter_complex", flt, "-map", "[vfr]", "-frames:v", "1", str(out)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=40, shell=False)
        except subprocess.TimeoutExpired:
            raise err(504, "preview_timeout", "Tempo esgotado ao gerar a prévia.") from None
        if r.returncode != 0 or not out.exists():
            raise err(500, "preview_failed", "Falha ao gerar a prévia.")
        return out.read_bytes()


# ------------------------------------------------------------------------------------------------ vídeo de teste PRIVADO
TEST_VIDEO_TTL_S = 24 * 3600
TEST_SECONDS = (4, 22)


def make_test_video(db: Session, court: Court, version: FrameVersion, day: date, seconds: int = 6) -> dict:
    """Gera um MP4 de teste PRIVADO com a MESMA composição da produção (moldura derivada + geometria de framing.py) sobre uma fonte
    sintética autorizada (lavfi). Não cria evento de replay, não entra na fila de upload, não usa endpoints de publicação e não toca em
    buffers, botoeiras ou motores. O arquivo fica em armazenamento privado e expira (limpeza a cada geração)."""
    import secrets
    import subprocess
    import tempfile
    import time
    from pathlib import Path

    from . import framing, mediainfo
    from .config import settings

    if not TEST_SECONDS[0] <= seconds <= TEST_SECONDS[1]:
        raise err(422, "invalid_duration", f"A duração do teste deve ficar entre {TEST_SECONDS[0]} e {TEST_SECONDS[1]} segundos.")
    occupied, _ = occupied_slots(db, court, version, day)
    png = render(db, version, occupied) if occupied else _read_png(version.storage_key, version.sha256)
    layout = framing.validate_layout(json.loads(version.layout_json))
    window = framing.validate_window(json.loads(version.window_json), version.width, version.height)
    geom = framing.compute(layout, 1080, 1920, version.width, version.height, window)
    vid = framing.video_geometry(geom["window"], 1280, 720, layout)
    flt = ";".join(framing.build_filters(geom, vid, layout, src="0:v", frame="2:v"))
    token = secrets.token_hex(16)
    key = storage.make_key(court.arena_id, "adtests", f"{token}.mp4")
    out_dir = storage.path_for(storage.make_key(court.arena_id, "adtests", "x.mp4")).parent
    out_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for old in out_dir.glob("*.mp4"):                                    # retenção: remove testes antigos
        try:
            if now - old.stat().st_mtime > TEST_VIDEO_TTL_S:
                old.unlink()
        except OSError:
            pass
    with tempfile.TemporaryDirectory(dir=storage.root()) as tmp:
        src, part = Path(tmp) / "frame.png", Path(tmp) / "teste.mp4"
        src.write_bytes(png)
        cmd = [settings.ffmpeg_bin, "-y", "-v", "error", "-nostdin", "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=25:duration={seconds}",
               "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-loop", "1", "-framerate", "25", "-i", str(src),
               "-filter_complex", flt, "-map", "[vfr]", "-map", "1:a", "-t", str(seconds),
               "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(part)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, shell=False)
        except subprocess.TimeoutExpired:
            raise err(504, "test_video_timeout", "Tempo esgotado ao gerar o vídeo de teste.") from None
        if r.returncode != 0 or not part.exists():
            raise err(500, "test_video_failed", "Falha ao gerar o vídeo de teste.")
        try:
            info = mediainfo.video_info(part)
        except Exception:
            raise err(500, "test_video_invalid", "O vídeo de teste gerado é inválido.") from None
        if (info.width, info.height) != (1080, 1920) or info.video_codec != "h264":
            raise err(500, "test_video_invalid", "O vídeo de teste não tem o formato esperado (1080×1920 H.264).")
        storage.ensure_parent(key)
        part.replace(storage.path_for(key))
    return {"id": token, "width": info.width, "height": info.height, "duration": round(info.duration, 2), "codec": info.video_codec,
            "hasAudio": info.has_audio, "occupiedSlots": sorted(o["slot"] for o in occupied), "private": True,
            "expiresInS": TEST_VIDEO_TTL_S}


# ------------------------------------------------------------------------------------------------ manifesto para o agente
def attach_ads(db: Session, court: Court, manifest: dict, today: date | None = None) -> None:
    """Acrescenta `ads` a cada moldura do manifesto (campo OPCIONAL: agentes atuais o ignoram e seguem usando a moldura-base)."""
    today = today or ad_rules.today_sp()
    for fid, entry in manifest.get("frames", {}).items():
        try:
            v = db.get(FrameVersion, entry["versionId"])
            if not v or v.arena_id != court.arena_id:
                continue
            entry["ads"] = variants_for(db, court, v, today)
        except HTTPException as exc:
            entry["ads"] = {"state": "unavailable", "validUntil": today.isoformat(), "variants": [], "incompatible": [],
                            "error": exc.detail.get("code") if isinstance(exc.detail, dict) else "error"}


def derived_ids_for_court(manifest: dict) -> set[str]:
    return {x["versionId"] for e in manifest.get("frames", {}).values() for x in (e.get("ads") or {}).get("variants", [])}
