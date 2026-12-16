"""Agenda sazonal da Quadra 02: regras puras, sem acesso a DB/serviços."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

TZ = "America/Sao_Paulo"
MAX_SLOTS = 12


def normalize(data):
    if not isinstance(data, dict):
        raise ValueError("agenda inválida")
    enabled = data.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("enabled deve ser booleano")
    default = data.get("defaultFrameId") or None
    if default is not None and (not isinstance(default, str) or len(default) > 80 or len(default) < 8):
        raise ValueError("moldura padrão inválida")
    slots = data.get("slots", [])
    if not isinstance(slots, list) or len(slots) > MAX_SLOTS:
        raise ValueError("agenda tem eventos demais")
    parsed = []
    for slot in slots:
        if not isinstance(slot, dict) or set(slot) != {"start", "end", "frameId"}:
            raise ValueError("campos da agenda inválidos")
        a, b, fid = slot["start"], slot["end"], slot["frameId"]
        if type(a) is not str or type(b) is not str or type(fid) is not str or not 8 <= len(fid) <= 80:
            raise ValueError("período ou moldura inválidos")
        try:
            start, end = date.fromisoformat(a), date.fromisoformat(b)
        except (TypeError, ValueError) as e:
            raise ValueError("data deve ter formato AAAA-MM-DD") from e
        if start.isoformat() != a or end.isoformat() != b or start > end:
            raise ValueError("intervalo de datas inválido")
        if end.year > start.year + 1:
            raise ValueError("evento longo demais")
        parsed.append((start, end, fid))
    parsed.sort(key=lambda r: (r[0], r[1]))
    for prev, curr in zip(parsed, parsed[1:]):
        if curr[0] <= prev[1]:
            raise ValueError("eventos da agenda se sobrepõem")
    if enabled and not default:
        raise ValueError("selecione a moldura padrão antes de ativar")
    return {"enabled": enabled, "defaultFrameId": default,
            "slots": [{"start": a.isoformat(), "end": b.isoformat(), "frameId": f}
                      for a, b, f in parsed]}


def select_frame(schedule, at=None):
    """Escolhe no fuso da quadra; eventos têm início e fim inclusivos."""
    at = at or datetime.now(ZoneInfo(TZ))
    if at.tzinfo is None:
        raise ValueError("instante sem fuso")
    day = at.astimezone(ZoneInfo(TZ)).date()
    if schedule.get("enabled") is True:
        for slot in schedule.get("slots", []):
            if date.fromisoformat(slot["start"]) <= day <= date.fromisoformat(slot["end"]):
                return slot["frameId"], "seasonal"
    return schedule.get("defaultFrameId"), "default"
