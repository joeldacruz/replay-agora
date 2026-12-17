"""Escolha LOCAL da moldura (base ou derivada com publicidade) a partir do manifesto da central — regras puras, sem rede e sem disco.

Contrato (campo OPCIONAL `ads` de cada moldura em `/remote/vibe-schedule/{court}`):
    ads = {"state": "ok|incompatible|unavailable", "validUntil": "AAAA-MM-DD",
           "variants": [{"from": "AAAA-MM-DD", "to": "AAAA-MM-DD", "versionId": "...", "sha256": "<64 hex>", "bytes": N}]}
Regras de segurança/expiração (a publicidade nunca fica ativa indefinidamente sem a central):
  * só vale variante cujo intervalo contém a data LOCAL (America/Sao_Paulo) e que seja anterior ou igual a `validUntil`;
  * data fora de qualquer variante, depois de `validUntil`, ou estado diferente de "ok" => volta à MOLDURA-BASE (sem publicidade);
  * qualquer campo inválido invalida a variante (nunca "chuta"); a moldura-base nunca é alterada nem tem o id substituído.
O recibo para a central informa o que foi EFETIVAMENTE aplicado (revisão + versionId + SHA-256).
"""
from __future__ import annotations

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

TZ = "America/Sao_Paulo"
_SHA = re.compile(r"^[0-9a-f]{64}\Z")
_ID = re.compile(r"^[A-Za-z0-9_-]{8,40}\Z")


def local_today(now: datetime | None = None) -> date:
    now = now or datetime.now(ZoneInfo(TZ))
    if now.tzinfo is None:
        raise ValueError("instante sem fuso")
    return now.astimezone(ZoneInfo(TZ)).date()


def _day(v) -> date | None:
    try:
        d = date.fromisoformat(v) if isinstance(v, str) else None
    except ValueError:
        return None
    return d if d and d.isoformat() == v else None


def pick(entry: dict, today: date) -> dict:
    """Devolve {versionId, sha256, bytes, source: 'ads'|'base', reason?}. `entry` = moldura do manifesto (com a base nos campos usuais)."""
    base = {"versionId": entry["versionId"], "sha256": entry["sha256"], "bytes": entry["bytes"], "source": "base"}
    ads = entry.get("ads")
    if not isinstance(ads, dict) or ads.get("state") != "ok":
        return {**base, "reason": "sem publicidade vigente (estado do manifesto)"}
    until = _day(ads.get("validUntil"))
    if until is None or today > until:
        return {**base, "reason": "manifesto de publicidade expirado: voltando à moldura-base"}
    for v in ads.get("variants") or []:
        if not isinstance(v, dict):
            continue
        a, b = _day(v.get("from")), _day(v.get("to"))
        if (a and b and a <= today <= b and a <= b and isinstance(v.get("versionId"), str) and _ID.match(v["versionId"])
                and isinstance(v.get("sha256"), str) and _SHA.match(v["sha256"]) and type(v.get("bytes")) is int and v["bytes"] > 0):
            return {"versionId": v["versionId"], "sha256": v["sha256"], "bytes": v["bytes"], "source": "ads"}
    return {**base, "reason": "nenhuma publicidade vigente hoje"}


def receipt(manifest: dict, picked: dict, ok: bool = True, error: str | None = None) -> dict:
    """Corpo de POST /remote/vibe-schedule/{court}/receipt: o que o agente EFETIVAMENTE aplicou."""
    body = {"revision": manifest["revision"], "versionId": picked["versionId"], "sha256": picked["sha256"], "ok": bool(ok)}
    if error:
        body["error"] = str(error)[:300]
    return body
