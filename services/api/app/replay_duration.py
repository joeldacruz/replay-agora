"""Duração do replay por quadra: regras de negócio compartilhadas pela API da Gestão e pelo contrato do agente.

Valor desejado = `court_settings.pre_s` (fonte única). Estado da sincronização = `court_replay_durations`.
Só o AGENTE confirma 'applied' (ver routers/agent_remote.py); a Gestão apenas pede.
"""
from fastapi import HTTPException
from sqlalchemy.orm import Session

from . import audit, capacity, remote_config as rc
from .db import utcnow
from .models import (REPLAY_DURATION_DEFAULT, REPLAY_DURATION_OPTIONS, Court, CourtReplayDuration, CourtSetting, LocalServer)

OFFLINE_WARN = ("offline", "never_connected", "revoked")


def err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, **extra})


def valid_seconds(v) -> bool:
    return type(v) is int and v in REPLAY_DURATION_OPTIONS


def court_server(db: Session, court: Court) -> LocalServer | None:
    cs = db.get(CourtSetting, court.id)
    srv = db.get(LocalServer, cs.server_id) if cs and cs.server_id else None
    # defesa em profundidade: servidor TEM de ser da mesma arena da quadra
    if srv and (srv.arena_id != court.arena_id or srv.status == "revoked"):
        return None
    return srv


def describe(db: Session, court: Court, now=None) -> dict:
    now = now or utcnow()
    cs = db.get(CourtSetting, court.id)
    row = db.get(CourtReplayDuration, court.id)
    srv = court_server(db, court)
    pre = cs.pre_s if cs else REPLAY_DURATION_DEFAULT
    effective = int(pre) if float(pre).is_integer() else pre      # valor não inteiro (Portal Dev) é exibido como inválido
    state = row.state if row else "default"
    agent_state = rc.server_state(db, srv, now) if srv else "no_server"
    return {
        "courtId": court.id, "label": court.label, "number": court.number, "localCourtKey": court.local_court_key,
        "options": list(REPLAY_DURATION_OPTIONS), "defaultS": REPLAY_DURATION_DEFAULT,
        "seconds": effective, "configured": row is not None, "valid": valid_seconds(effective),
        "version": row.version if row else 0, "state": state,
        "appliedS": row.applied_s if row and row.state == "applied" and row.applied_version == row.version else None,
        "appliedAt": row.applied_at.isoformat() + "Z" if row and row.applied_at and row.state == "applied" else None,
        "requestedAt": row.requested_at.isoformat() + "Z" if row else None,
        "error": row.error if row and row.state == "failed" else None,
        "linked": srv is not None, "agent": agent_state, "waitingForAgent": (row is not None and row.state in ("pending", "delivered") and agent_state in OFFLINE_WARN),
        "nextTrigger": "A alteração vale a partir do próximo acionamento após a confirmação do agente.",
    }


def request_change(db: Session, court: Court, seconds, actor_id: str | None, expected_version: int | None = None) -> dict:
    if not valid_seconds(seconds):
        raise err(422, "invalid_duration", "Duração inválida. Use 10, 15, 20 ou 30 segundos.", options=list(REPLAY_DURATION_OPTIONS))
    srv = court_server(db, court)
    if not srv or not db.get(CourtSetting, court.id):
        raise err(409, "court_not_linked", "Esta quadra ainda não está vinculada a um servidor local ativo. Peça à equipe técnica (Portal).")
    if court.status != "active":
        raise err(409, "court_inactive", "A quadra precisa estar ativa para receber a nova duração.")
    cs = db.get(CourtSetting, court.id)
    row = db.get(CourtReplayDuration, court.id)
    if expected_version is not None and expected_version != (row.version if row else 0):
        raise err(409, "version_conflict", "A configuração mudou desde que você abriu a tela. Recarregue.", currentVersion=row.version if row else 0)
    before = {"seconds": cs.pre_s, "state": row.state if row else "default", "version": row.version if row else 0}
    now = utcnow()
    if row and row.requested_s == seconds and row.state in ("pending", "delivered", "applied") and cs.pre_s == seconds:
        return {**describe(db, court, now), "unchanged": True}          # repetição idempotente: nenhuma nova ordem
    if row is None:
        row = CourtReplayDuration(court_id=court.id, arena_id=court.arena_id, server_id=srv.id, version=1, requested_s=seconds,
                                  state="pending", requested_by=actor_id, requested_at=now)
        db.add(row)
    else:
        # compare-and-swap: dois pedidos simultâneos não geram a mesma versão nem se sobrescrevem em silêncio
        n = (db.query(CourtReplayDuration).filter_by(court_id=court.id, version=row.version)
             .update({"version": row.version + 1, "requested_s": seconds, "state": "pending", "server_id": srv.id,
                      "requested_by": actor_id, "requested_at": now, "delivered_at": None, "applied_at": None, "error": None},
                     synchronize_session=False))
        if n != 1:
            raise err(409, "version_conflict", "Outra alteração foi feita ao mesmo tempo. Recarregue.")
        db.refresh(row)
    cs.pre_s = float(seconds)
    cs.row_version += 1
    cs.updated_at = now
    audit.record(db, actor_id, court.arena_id, "court.replay_duration.set", "court", court.id,
                 {"before": before, "after": {"seconds": seconds, "version": row.version}, "serverId": srv.id})
    db.flush()
    return describe(db, court, now)
