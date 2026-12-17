"""Consumidor das molduras (base e DERIVADAS com patrocinadores) por quadra: validação, cache privado, funcionamento offline, expiração,
retorno à moldura-base, rollback seguro e recibo REAL de aplicação.

Isolado: não inicia AgentService, captura, FFmpeg nem serviços; só consulta `/remote/vibe-schedule/*` (GET) e envia o recibo. A troca de
patrocinador/moldura acontece SEM reiniciar motores: o motor de replay apenas chama `current_frame(...)` no instante de gerar cada MP4.
Cada quadra tem cache, trava, snapshot e recibo próprios (sincronização independente).

Cache (pasta privada 0700):  frames/<sha256>.png (0600) · state/<QUADRA>.manifest.json (último VÁLIDO) · .prev.json (anterior) · .receipt.json
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import struct
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

from . import framing, sponsor_variants as sv

COURT_KEYS = ("QUADRA_01", "QUADRA_02")
TZ = "America/Sao_Paulo"
FRAME_SIZE = (1080, 1920)
MAX_PNG = 16 * 1024 * 1024
_SHA = re.compile(r"^[0-9a-f]{64}\Z")
_ID = re.compile(r"^[A-Za-z0-9_-]{8,80}\Z")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class FrameSyncError(Exception):
    """Falha segura: o estado efetivo anterior permanece."""


# ------------------------------------------------------------------------------------------------ utilidades de arquivo
def _private(root) -> Path:
    root = Path(root)
    if root.is_symlink():
        raise FrameSyncError("pasta de cache não pode ser link simbólico")
    root = root.resolve(strict=True)
    if not root.is_dir() or root.stat().st_mode & 0o077:
        raise FrameSyncError("pasta de cache deve ser privada (0700)")
    for sub in ("frames", "state"):
        p = root / sub
        if p.is_symlink():
            raise FrameSyncError("subpasta de cache não pode ser link simbólico")
        p.mkdir(mode=0o700, exist_ok=True)
        os.chmod(p, 0o700)
    return root


def _atomic(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise FrameSyncError("destino não pode ser link simbólico")
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _png_dims(data: bytes) -> tuple[int, int]:
    if len(data) < 33 or data[:8] != _PNG_MAGIC or data[12:16] != b"IHDR":
        raise FrameSyncError("arquivo não é PNG válido")
    return struct.unpack(">II", data[16:24])


def verify_png(data: bytes, sha: str, size: int, dims: tuple[int, int] = FRAME_SIZE) -> None:
    if len(data) != size or not 33 <= size <= MAX_PNG:
        raise FrameSyncError("tamanho do PNG diverge do manifesto")
    if hashlib.sha256(data).hexdigest() != sha:
        raise FrameSyncError("SHA-256 do PNG diverge do manifesto")
    if _png_dims(data) != dims:
        raise FrameSyncError("dimensões do PNG divergem da moldura-base")


# ------------------------------------------------------------------------------------------------ validação do manifesto
def _day(v):
    try:
        d = date.fromisoformat(v) if isinstance(v, str) else None
    except ValueError:
        return None
    return d if d and d.isoformat() == v else None


def validate_manifest(m, court_key: str, expected_arena_id: str) -> dict:
    """Estrita: o agente só confia no que validar. Quadra/arena divergentes, tamanhos/SHA inválidos ou composição inválida => recusa."""
    if not isinstance(m, dict) or m.get("schema") != 1 or m.get("courtKey") != court_key or court_key not in COURT_KEYS:
        raise FrameSyncError("manifesto de outra quadra ou formato desconhecido")
    if m.get("arenaId") != expected_arena_id:
        raise FrameSyncError("manifesto de outra arena")
    if m.get("timezone") != TZ or not isinstance(m.get("revision"), str) or not (_SHA.match(m["revision"]) or m["revision"] == "new"):
        raise FrameSyncError("fuso ou revisão inválidos")
    frames = m.get("frames")
    if not isinstance(frames, dict) or len(frames) > 24:
        raise FrameSyncError("molduras inválidas")
    for fid, e in frames.items():
        if not isinstance(e, dict) or e.get("frameId") != fid or not _ID.match(fid):
            raise FrameSyncError("moldura com identificador inválido")
        if not (isinstance(e.get("versionId"), str) and _ID.match(e["versionId"]) and isinstance(e.get("sha256"), str) and _SHA.match(e["sha256"])
                and type(e.get("bytes")) is int and 33 <= e["bytes"] <= MAX_PNG):
            raise FrameSyncError("versão da moldura inválida")
        if (e.get("width"), e.get("height")) != FRAME_SIZE or e.get("out") != "1080x1920":
            raise FrameSyncError("moldura precisa ser vertical 1080×1920")
        try:
            e["layout"] = framing.validate_layout(e.get("layout"))
            e["window"] = framing.validate_window(e.get("window"), *FRAME_SIZE)
            framing.compute(e["layout"], *framing.parse_size(e["out"]), e["width"], e["height"], e["window"])
        except (ValueError, TypeError, KeyError):
            raise FrameSyncError("composição da moldura inválida") from None
        ads = e.get("ads")
        if ads is not None and not _valid_ads(ads):
            e["ads"] = None                                         # publicidade malformada é ignorada (usa a base), nunca "chutada"
    enabled, default, slots = m.get("enabled"), m.get("defaultFrameId"), m.get("slots", [])
    if type(enabled) is not bool or not isinstance(slots, list) or len(slots) > 12:
        raise FrameSyncError("agenda inválida")
    if default is not None and default not in frames:
        raise FrameSyncError("moldura padrão ausente do manifesto")
    parsed = []
    for s in slots:
        if not isinstance(s, dict) or set(s) != {"start", "end", "frameId"} or s["frameId"] not in frames or not _day(s["start"]) or not _day(s["end"]):
            raise FrameSyncError("evento da agenda inválido")
        parsed.append((_day(s["start"]), _day(s["end"])))
    if any(a > b for a, b in parsed) or any(y[0] <= x[1] for x, y in zip(sorted(parsed), sorted(parsed)[1:])):
        raise FrameSyncError("eventos da agenda inválidos ou sobrepostos")
    if enabled and not default:
        raise FrameSyncError("agenda ativa sem moldura padrão")
    return m


def _valid_ads(ads) -> bool:
    if not isinstance(ads, dict) or ads.get("state") not in ("ok", "incompatible", "unavailable") or _day(ads.get("validUntil")) is None:
        return False
    for v in ads.get("variants") or []:
        if not (isinstance(v, dict) and _day(v.get("from")) and _day(v.get("to")) and isinstance(v.get("versionId"), str) and _ID.match(v["versionId"])
                and isinstance(v.get("sha256"), str) and _SHA.match(v["sha256"]) and type(v.get("bytes")) is int and 33 <= v["bytes"] <= MAX_PNG):
            return False
    return True


# ------------------------------------------------------------------------------------------------ seleção (pura, offline)
def pick_frame_id(m: dict, today: date) -> tuple[str | None, str]:
    if m.get("enabled") is True:
        for s in m.get("slots", []):
            if _day(s["start"]) <= today <= _day(s["end"]):
                return s["frameId"], "seasonal"
    return m.get("defaultFrameId"), "default"


def select(m: dict, today: date) -> dict | None:
    """Moldura efetiva HOJE (base ou derivada) a partir do manifesto validado. None = sem moldura (motor segue o comportamento legado)."""
    fid, source = pick_frame_id(m, today)
    if not fid:
        return None
    e = m["frames"][fid]
    p = sv.pick(e, today)
    return {"frameId": fid, "source": source, "versionId": p["versionId"], "sha256": p["sha256"], "bytes": p["bytes"], "adsSource": p["source"],
            "reason": p.get("reason"), "layout": e["layout"], "window": e["window"], "out": e["out"], "width": e["width"], "height": e["height"],
            "base": {"versionId": e["versionId"], "sha256": e["sha256"], "bytes": e["bytes"]}, "revision": m["revision"]}


def _needed(m: dict) -> list[tuple[str, str, int, tuple[int, int]]]:
    """Todos os PNGs que precisam estar em cache (bases + variantes) para operar offline pelo horizonte do manifesto."""
    need, seen = [], set()
    for e in m["frames"].values():
        for vid, sha, size in [(e["versionId"], e["sha256"], e["bytes"])] + [(v["versionId"], v["sha256"], v["bytes"]) for v in ((e.get("ads") or {}).get("variants") or [])]:
            if sha not in seen:
                seen.add(sha)
                need.append((vid, sha, size, (e["width"], e["height"])))
    return need


# ------------------------------------------------------------------------------------------------ estado local
def _paths(root: Path, court: str) -> dict[str, Path]:
    s = root / "state"
    return {"cur": s / f"{court}.manifest.json", "prev": s / f"{court}.manifest.prev.json", "receipt": s / f"{court}.receipt.json", "lock": s / f"{court}.lock"}


def _load(path: Path):
    try:
        if path.is_symlink():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_snapshot(cache_dir, court_key: str, expected_arena_id: str) -> dict | None:
    root = _private(cache_dir)
    m = _load(_paths(root, court_key)["cur"])
    if m is None:
        return None
    try:
        return validate_manifest(m, court_key, expected_arena_id)
    except FrameSyncError:
        return None                                                  # snapshot adulterado/inválido: ignora (nunca usa)


def _cached(root: Path, sha: str, size: int, dims) -> bool:
    p = root / "frames" / f"{sha}.png"
    if p.is_symlink() or not p.is_file():
        return False
    try:
        verify_png(p.read_bytes(), sha, size, dims)
        return True
    except (FrameSyncError, OSError):
        return False


def current_frame(cache_dir, court_key: str, expected_arena_id: str, *, today: date | None = None, verify: bool = True) -> dict | None:
    """Chamado pelo motor a cada replay: devolve o dict de moldura para `build_final(frame=...)` ({localPath, sha256, width, height, out, layout,
    window}) a partir do ÚLTIMO snapshot válido e do cache — 100 % offline. Patrocínio vencido/ausente/corrompido => moldura-base; base ausente => None."""
    today = today or sv.local_today()
    root = _private(cache_dir)
    m = load_snapshot(root, court_key, expected_arena_id)
    if m is None:
        return None
    sel = select(m, today)
    if sel is None:
        return None
    for versionId, sha, size, kind in ((sel["versionId"], sel["sha256"], sel["bytes"], sel["adsSource"]), (sel["base"]["versionId"], sel["base"]["sha256"], sel["base"]["bytes"], "base")):
        p = root / "frames" / f"{sha}.png"
        ok = (_cached(root, sha, size, (sel["width"], sel["height"])) if verify else p.is_file() and not p.is_symlink() and p.stat().st_size == size)
        if ok:
            return {"localPath": str(p), "sha256": sha, "width": sel["width"], "height": sel["height"], "out": sel["out"], "layout": sel["layout"],
                    "window": sel["window"], "versionId": versionId, "frameId": sel["frameId"], "source": kind, "scheduleSource": sel["source"],
                    "revision": sel["revision"], "fellBackToBase": kind == "base" and sel["adsSource"] == "ads"}
    return None


# ------------------------------------------------------------------------------------------------ sincronização de UMA quadra
def _fetch_manifest(client, court_key: str):
    return client.call("GET", f"/remote/vibe-schedule/{court_key}")


def _download(client, version_id: str, sha: str, size: int, dims) -> bytes:
    resp = client.request_raw("GET", f"/remote/vibe-schedule/assets/{version_id}", timeout=60)
    data = resp.content
    verify_png(data, sha, size, dims)
    return data


def _post_receipt(client, court_key: str, body: dict) -> bool:
    try:
        client.call("POST", f"/remote/vibe-schedule/{court_key}/receipt", json=body)
        return True
    except Exception:                                                # rede/central indisponível: tenta de novo no próximo ciclo
        return False


def _is_network(exc: Exception) -> bool:
    status = getattr(exc, "status", None)
    return status is None or status >= 500


def _parse_ts(v):
    try:
        return datetime.fromisoformat(v.rstrip("Z")) if isinstance(v, str) else None
    except ValueError:
        return None


def sync_court(client, cache_dir, court_key: str, *, expected_arena_id: str, today: date | None = None, now: datetime | None = None) -> dict:
    """Um ciclo para UMA quadra. Nunca lança por falha de rede (opera do cache). Erros de validação/integridade mantêm o estado anterior (rollback)
    e, quando o alvo é identificável, informam FALHA à central com revisão/versionId/SHA do alvo."""
    if court_key not in COURT_KEYS:
        raise FrameSyncError("quadra fora da lista permitida")
    today = today or sv.local_today()
    root = _private(cache_dir)
    pth = _paths(root, court_key)
    report: dict = {"courtKey": court_key, "offline": False, "downloaded": 0, "switched": False, "receipt": None}
    with pth["lock"].open("a+b") as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        new, error = None, None
        try:
            new = validate_manifest(_fetch_manifest(client, court_key), court_key, expected_arena_id)
        except FrameSyncError as exc:
            error = f"manifesto recusado: {exc}"
        except Exception as exc:
            if not _is_network(exc):
                raise
            report["offline"] = True
        failure_target = None
        if new is not None:
            try:
                for vid, sha, size, dims in _needed(new):
                    if not _cached(root, sha, size, dims):
                        _atomic(root / "frames" / f"{sha}.png", _download(client, vid, sha, size, dims))
                        report["downloaded"] += 1
            except FrameSyncError as exc:
                error, failure_target = f"download recusado: {exc}", new
            except Exception as exc:
                if not _is_network(exc):
                    raise
                report["offline"] = True                              # arquivos incompletos: não troca o snapshot
                new = None
        if new is not None and error is None:
            if pth["cur"].exists() and not pth["cur"].is_symlink():
                os.replace(pth["cur"], pth["prev"])
            report["switched"] = _load(pth["prev"]) != new
            _atomic(pth["cur"], json.dumps(new, sort_keys=True).encode())
        elif error:
            report["error"] = error                                   # snapshot anterior permanece em uso (rollback)
        snap = new if (new is not None and error is None) else load_snapshot(root, court_key, expected_arena_id)
        report["revision"] = snap["revision"] if snap else None
        target = failure_target or snap
        if target is None:
            return report
        sel = select(target, today)
        report["selection"] = {k: sel[k] for k in ("frameId", "source", "versionId", "sha256", "adsSource")} if sel else None
        if sel is None:
            return report
        applied = current_frame(root, court_key, expected_arena_id, today=today) if snap is not None else None
        ok = error is None and applied is not None and applied["sha256"] == sel["sha256"]
        body = {"revision": target["revision"], "versionId": sel["versionId"], "sha256": sel["sha256"], "ok": bool(ok)}
        if not ok:
            body["error"] = (error or "arquivo da moldura indisponível no cache")[:240] + (f" (em uso: {applied['source']})" if applied else " (nenhuma moldura em uso)")
        rec = _load(pth["receipt"]) or {}
        asked, posted_at = _parse_ts(target.get("syncRequestedAt")), _parse_ts(rec.get("postedAt"))
        need = rec.get("body") != body or bool(rec.get("pending")) or bool(asked and (posted_at is None or asked > posted_at))
        if need:
            posted = _post_receipt(client, court_key, body)
            stamp = (now or datetime.now(timezone.utc)).replace(tzinfo=None).isoformat() + "Z"
            _atomic(pth["receipt"], json.dumps({"body": body, "pending": not posted, "postedAt": stamp if posted else rec.get("postedAt")}, sort_keys=True).encode())
            report["receipt"] = "posted" if posted else "pending"
        else:
            report["receipt"] = "unchanged"
        report["receiptBody"] = body
    return report
