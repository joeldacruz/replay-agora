"""Planejamento PURO de "Aplicar moldura" (agora / agendar período / definir como padrão) sobre a agenda sazonal existente.

Reaproveita o modelo da agenda atual ({enabled, defaultFrameId, slots:[{start,end,frameId}]}, sem sobreposições): não cria infraestrutura
paralela. Nunca altera a agenda silenciosamente: quando há programação sazonal vigente ou sobreposição, o plano exige uma ESCOLHA explícita
(`conflict`) e descreve em português cada mudança. Uma moldura efetiva por quadra em cada instante é garantida por `normalize`.
"""
from __future__ import annotations

from datetime import date, timedelta

from .routers.vibe_schedule_rules import MAX_SLOTS, normalize

MODES = ("now", "schedule", "default")
CHOICES = ("replace", "temporary")


class NeedsChoice(Exception):
    def __init__(self, kind: str, message: str, options: list[dict]):
        super().__init__(message)
        self.kind, self.message, self.options = kind, message, options


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _fmt(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def _slot(start: date, end: date, frame_id: str) -> dict:
    return {"start": start.isoformat(), "end": end.isoformat(), "frameId": frame_id}


def current_slot(schedule: dict, today: date) -> dict | None:
    if not schedule.get("enabled"):
        return None
    for s in schedule.get("slots", []):
        if _d(s["start"]) <= today <= _d(s["end"]):
            return s
    return None


def next_change(schedule: dict, today: date) -> dict | None:
    """Próxima troca de moldura programada (depois de hoje): início de evento futuro ou fim do evento vigente."""
    if not schedule.get("enabled"):
        return None
    cur = current_slot(schedule, today)
    if cur:
        nd = _d(cur["end"]) + timedelta(days=1)
        nxt = next((s for s in schedule["slots"] if _d(s["start"]) == nd), None)
        return {"date": nd.isoformat(), "frameId": nxt["frameId"] if nxt else schedule.get("defaultFrameId")}
    fut = [s for s in schedule["slots"] if _d(s["start"]) > today]
    return {"date": fut[0]["start"], "frameId": fut[0]["frameId"]} if fut else None


def effective_frame(schedule: dict, today: date) -> tuple[str | None, str]:
    cur = current_slot(schedule, today)
    if cur:
        return cur["frameId"], "seasonal"
    return schedule.get("defaultFrameId"), "default"


def _carve(slots: list[tuple[date, date, str]], start: date, end: date) -> tuple[list[tuple[date, date, str]], list[str]]:
    """Abre o intervalo [start,end] removendo/aparando/dividindo os eventos que o cobrem. Retorna (novos eventos, descrições)."""
    out, notes = [], []
    for s, e, f in slots:
        if e < start or s > end:
            out.append((s, e, f))
            continue
        if s >= start and e <= end:
            notes.append(f"remove o período {_fmt(s)} a {_fmt(e)}")
            continue
        if s < start and e > end:
            out += [(s, start - timedelta(days=1), f), (end + timedelta(days=1), e, f)]
            notes.append(f"divide o período {_fmt(s)} a {_fmt(e)} em dois")
        elif s < start:
            out.append((s, start - timedelta(days=1), f))
            notes.append(f"encurta o período {_fmt(s)} a {_fmt(e)} para terminar em {_fmt(start - timedelta(days=1))}")
        else:
            out.append((end + timedelta(days=1), e, f))
            notes.append(f"encurta o período {_fmt(s)} a {_fmt(e)} para começar em {_fmt(end + timedelta(days=1))}")
    return out, notes


def plan_apply(schedule: dict, frame_id: str, mode: str, today: date, *, start: str | None = None, end: str | None = None,
               conflict: str | None = None, names: dict[str, str] | None = None) -> dict:
    """Retorna {schedule: nova agenda, changes: [texto], effectiveToday: frameId, nextChange}. Levanta NeedsChoice quando houver programação
    vigente/sobreposição e `conflict` não foi informado."""
    names = names or {}
    nm = lambda fid: names.get(fid) or "outra moldura"
    if mode not in MODES:
        raise ValueError("modo inválido")
    if conflict is not None and conflict not in CHOICES:
        raise ValueError("escolha inválida")
    cur = normalize(schedule)
    slots = [(_d(s["start"]), _d(s["end"]), s["frameId"]) for s in cur["slots"]]
    default, enabled, changes = cur["defaultFrameId"], cur["enabled"], []

    if mode == "default":
        changes.append(f"Define '{nm(frame_id)}' como moldura padrão" + (f" (antes: '{nm(default)}')" if default and default != frame_id else ""))
        default = frame_id
        vig = current_slot(cur, today)
        if vig:
            changes.append(f"Atenção: o período sazonal '{nm(vig['frameId'])}' ({_fmt(_d(vig['start']))} a {_fmt(_d(vig['end']))}) continua valendo; "
                           "a nova padrão aparece fora dos períodos programados")
    elif mode == "schedule":
        if not start or not end:
            raise ValueError("informe o início e o fim do período")
        s, e = _d(start), _d(end)
        if e < s:
            raise ValueError("o fim do período não pode ser anterior ao início")
        overlapping = [(a, b, f) for a, b, f in slots if not (b < s or a > e)]
        if overlapping and conflict != "replace":
            raise NeedsChoice("overlap", "O período escolhido se sobrepõe à programação existente.",
                              [{"choice": "replace", "label": "Substituir os períodos sobrepostos pela nova moldura",
                                "effects": _carve(slots, s, e)[1]}])
        slots, notes = _carve(slots, s, e) if overlapping else (slots, [])
        slots.append((s, e, frame_id))
        changes += [f"Programa '{nm(frame_id)}' de {_fmt(s)} a {_fmt(e)}", *notes]
        if not default:
            raise ValueError("defina uma moldura padrão antes de programar períodos")
    else:                                                                    # now
        vig = current_slot(cur, today)
        if vig:
            vs, ve = _d(vig["start"]), _d(vig["end"])
            if conflict is None:
                raise NeedsChoice("seasonal_active", f"Há programação sazonal vigente: '{nm(vig['frameId'])}' até {_fmt(ve)}.", [
                    {"choice": "temporary", "label": f"Usar a nova moldura até {_fmt(ve)} (depois a programação normal continua)",
                     "effects": [f"'{nm(frame_id)}' de {_fmt(today)} a {_fmt(ve)}", f"o período '{nm(vig['frameId'])}' termina em {_fmt(today - timedelta(days=1))}"
                                 if vs < today else f"o período '{nm(vig['frameId'])}' é removido"]},
                    {"choice": "replace", "label": "Substituir a programação atual (a nova moldura vira a padrão e o período vigente é cancelado)",
                     "effects": [f"'{nm(frame_id)}' passa a ser a padrão", f"o período '{nm(vig['frameId'])}' vigente é removido",
                                 "períodos futuros são mantidos"]}])
            slots = [x for x in slots if not (x[0] == vs and x[1] == ve and x[2] == vig["frameId"])]
            if conflict == "temporary":
                if vs < today:
                    slots.append((vs, today - timedelta(days=1), vig["frameId"]))
                slots.append((today, ve, frame_id))
                changes += [f"Usa '{nm(frame_id)}' de {_fmt(today)} a {_fmt(ve)} (troca temporária)",
                            f"O período '{nm(vig['frameId'])}' " + (f"passa a terminar em {_fmt(today - timedelta(days=1))}" if vs < today else "é removido")]
            else:
                default = frame_id
                changes += [f"Define '{nm(frame_id)}' como moldura padrão e cancela o período vigente '{nm(vig['frameId'])}'",
                            "Os períodos futuros programados continuam"]
        else:
            if default != frame_id:
                changes.append(f"Aplica '{nm(frame_id)}' agora, como moldura padrão" + (f" (antes: '{nm(default)}')" if default else ""))
            default = frame_id
            fut = next((x for x in sorted(slots) if x[0] > today), None)
            if fut:
                changes.append(f"Em {_fmt(fut[0])} entra '{nm(fut[2])}' conforme a programação existente (não foi alterada)")

    if not enabled and (slots or default):
        enabled = True
        changes.append("Ativa a programação de molduras desta quadra")
    if len(slots) > MAX_SLOTS:
        raise ValueError("a programação ficaria com períodos demais")
    new = normalize({"enabled": enabled, "defaultFrameId": default, "slots": [_slot(a, b, f) for a, b, f in sorted(slots)]})
    eff, source = effective_frame(new, today)
    return {"schedule": new, "changes": changes or ["Nenhuma alteração necessária"], "effectiveToday": eff, "effectiveSource": source,
            "nextChange": next_change(new, today), "unchanged": new == cur}
