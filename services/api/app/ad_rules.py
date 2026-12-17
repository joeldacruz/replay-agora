"""Vigência e conflitos de campanhas publicitárias — regras PURAS (sem banco, sem arquivos).

Fuso America/Sao_Paulo; início e término INCLUSIVOS; término vazio = sem prazo. Campanha em rascunho ou suspensa nunca entra em
composição. Duas campanhas ativas não podem ocupar o mesmo espaço, em alguma mesma quadra, em dias que se sobrepõem.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

TZ = "America/Sao_Paulo"
SLOTS = (1, 2, 3, 4)
MAX_HORIZON_DAYS = 31


def today_sp(now: datetime | None = None) -> date:
    now = now or datetime.now(ZoneInfo(TZ))
    if now.tzinfo is None:
        raise ValueError("instante sem fuso")
    return now.astimezone(ZoneInfo(TZ)).date()


def parse_day(value) -> date:
    if not isinstance(value, str):
        raise ValueError("data deve ser texto AAAA-MM-DD")
    try:
        d = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("data deve ter formato AAAA-MM-DD") from exc
    if d.isoformat() != value:
        raise ValueError("data deve ter formato AAAA-MM-DD")
    return d


def validate_period(start: date, end: date | None) -> None:
    if end is not None and end < start:
        raise ValueError("a data de encerramento não pode ser anterior ao início")
    if start.year < 2020 or start.year > 2100 or (end is not None and end.year > 2100):
        raise ValueError("data fora do intervalo permitido")


def is_active(start: date, end: date | None, enabled: bool, draft: bool, day: date) -> bool:
    return bool(enabled) and not draft and start <= day and (end is None or day <= end)


def phase(start: date, end: date | None, enabled: bool, draft: bool, day: date) -> str:
    """draft | suspended | scheduled | active | expired"""
    if draft:
        return "draft"
    if not enabled:
        return "suspended"
    if day < start:
        return "scheduled"
    if end is not None and day > end:
        return "expired"
    return "active"


def periods_overlap(a_start: date, a_end: date | None, b_start: date, b_end: date | None) -> bool:
    return a_start <= (b_end or date.max) and b_start <= (a_end or date.max)


def conflicts(new: dict, existing: list[dict]) -> list[dict]:
    """`new`/`existing`: {id, slot, courts:set, start, end, enabled, draft}. Retorna as campanhas existentes que colidem."""
    if new.get("draft") or not new.get("enabled", True):
        return []
    out = []
    for e in existing:
        if e["id"] == new.get("id") or e.get("draft") or not e.get("enabled", True) or e["slot"] != new["slot"]:
            continue
        if set(e["courts"]) & set(new["courts"]) and periods_overlap(new["start"], new["end"], e["start"], e["end"]):
            out.append(e)
    return out


def timeline(campaigns: list[dict], from_day: date, horizon_days: int) -> list[dict]:
    """Segmentos [from,to] (inclusivos) em que o CONJUNTO de campanhas ativas não muda, cobrindo `horizon_days` dias a partir de
    `from_day`. Segmentos vizinhos com o mesmo conjunto são unidos. Ex.: [{from,to,ids:[...]}]."""
    horizon_days = max(1, min(int(horizon_days), MAX_HORIZON_DAYS))
    segs: list[dict] = []
    for i in range(horizon_days):
        day = from_day + timedelta(days=i)
        ids = sorted(c["id"] for c in campaigns if is_active(c["start"], c["end"], c["enabled"], c["draft"], day))
        if segs and segs[-1]["ids"] == ids:
            segs[-1]["to"] = day
        else:
            segs.append({"from": day, "to": day, "ids": ids})
    return segs
