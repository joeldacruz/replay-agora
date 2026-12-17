"""Duração do replay do motor LEGADO por quadra: regras compartilhadas pela API da Gestão e pelo contrato do agente.

`court_replay_durations` é o único dono do valor. `court_settings.pre_s/post_s` (Portal Dev / AgentService) NÃO são tocados:
no motor legado a duração é a janela inteira ANTES do acionamento (segmentos já gravados até D s; não há parte posterior),
enquanto no AgentService o clipe é [t0-pre_s, t0+post_s]. São grandezas diferentes, então não compartilham campo.
Só o AGENTE confirma 'applied'; a Gestão apenas pede.
"""
from fastapi import HTTPException
from sqlalchemy.orm import Session

from . import audit, remote_config as rc
from .db import utcnow
from .models import (REPLAY_DURATION_DEFAULT, REPLAY_DURATION_OPTIONS, Court, CourtReplayDuration, CourtSetting, LocalServer)

OFFLINE_WARN = ("offline", "never_connected", "revoked")
SYNC_ONLINE_S = 150          # timer de 30 s: online se consultou nos últimos 5 ciclos; depois disso o pedido "aguarda o servidor"


def err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, **extra})


def options_text(sep: str = ", ", last: str = " ou ") -> str:
    """'10, 15, 20, 21 ou 30' — gerado da constante (nunca digitar a lista em mensagens)."""
    o = [str(x) for x in REPLAY_DURATION_OPTIONS]
    return sep.join(o[:-1]) + last + o[-1] if len(o) > 1 else o[0]


def valid_seconds(v) -> bool:
    return type(v) is int and v in REPLAY_DURATION_OPTIONS


def court_server(db: Session, court: Court) -> LocalServer | None:
    """Servidor ATUAL da quadra (leitura do vínculo feito no Portal Dev; nunca escreve em court_settings)."""
    cs = db.get(CourtSetting, court.id)
    srv = db.get(LocalServer, cs.server_id) if cs and cs.server_id else None
    if srv and (srv.arena_id != court.arena_id or srv.status == "revoked"):   # defesa em profundidade
        return None
    return srv


def describe(db: Session, court: Court, now=None) -> dict:
    now = now or utcnow()
    row = db.get(CourtReplayDuration, court.id)
    srv = court_server(db, court)
    agent_state = rc.server_state(db, srv, now) if srv else "no_server"        # heartbeat do AgentService completo (informativo)
    seen = srv.duration_sync_at if srv else None
    sync_state = "no_server" if not srv else "never" if not seen else "online" if (now - seen).total_seconds() <= SYNC_ONLINE_S else "offline"
    if row is None:
        state, seconds, source = "unverified", None, "none"
    elif row.requested_s is None:
        state, seconds, source = "observed", row.observed_s, "observed"
    else:
        state, seconds, source = row.state, row.requested_s, "requested"
    applied_ok = bool(row and row.state == "applied" and row.applied_version == row.version)
    drift = bool(applied_ok and row.observed_s is not None and row.observed_s != row.applied_s)
    pending = bool(row and row.state in ("pending", "delivered") and row.requested_s is not None)
    return {
        "courtId": court.id, "label": court.label, "number": court.number, "localCourtKey": court.local_court_key,
        "options": list(REPLAY_DURATION_OPTIONS), "defaultS": REPLAY_DURATION_DEFAULT,
        "seconds": seconds, "source": source, "valid": seconds is None or valid_seconds(seconds), "configured": bool(row and row.requested_s is not None),
        "version": row.version if row else 0, "state": state,
        "observedS": row.observed_s if row else None, "observedAt": row.observed_at.isoformat() + "Z" if row and row.observed_at else None,
        "drift": drift,
        "appliedS": row.applied_s if applied_ok else None,
        "appliedAt": row.applied_at.isoformat() + "Z" if applied_ok and row.applied_at else None,
        "requestedAt": row.requested_at.isoformat() + "Z" if row and row.requested_s is not None else None,
        "error": row.error if row and row.state == "failed" else None,
        "linked": srv is not None, "agent": agent_state, "sync": sync_state,
        "syncAt": seen.isoformat() + "Z" if seen else None,
        "waitingForAgent": pending and sync_state != "online",         # quem aplica é o sincronizador de duração, não o AgentService
        "nextTrigger": "A alteração vale a partir do próximo acionamento após a confirmação do agente.",
    }


def request_change(db: Session, court: Court, seconds, actor_id: str | None, expected_version: int | None = None) -> dict:
    if not valid_seconds(seconds):
        raise err(422, "invalid_duration", f"Duração inválida. Use {options_text()} segundos.", options=list(REPLAY_DURATION_OPTIONS))
    srv = court_server(db, court)
    if not srv:
        raise err(409, "court_not_linked", "Esta quadra ainda não está vinculada a um servidor local ativo. Peça à equipe técnica (Portal).")
    if court.status != "active":
        raise err(409, "court_inactive", "A quadra precisa estar ativa para receber a nova duração.")
    row = db.get(CourtReplayDuration, court.id)
    if expected_version is not None and expected_version != (row.version if row else 0):
        raise err(409, "version_conflict", "A configuração mudou desde que você abriu a tela. Recarregue.", currentVersion=row.version if row else 0)
    before = {"requested": row.requested_s if row else None, "observed": row.observed_s if row else None,
              "state": row.state if row else "unverified", "version": row.version if row else 0}
    now = utcnow()
    if row and row.requested_s == seconds and row.state in ("pending", "delivered", "applied") and row.server_id == srv.id:
        return {**describe(db, court, now), "unchanged": True}          # repetição idempotente: nenhuma nova ordem
    if row is None:
        db.add(CourtReplayDuration(court_id=court.id, arena_id=court.arena_id, server_id=srv.id, version=1, requested_s=seconds,
                                   state="pending", requested_by=actor_id, requested_at=now))
        try:
            db.flush()
        except Exception:                                                  # corrida: outro pedido criou a linha primeiro
            db.rollback()
            raise err(409, "version_conflict", "Outra alteração foi feita ao mesmo tempo. Recarregue.")
    else:
        # compare-and-swap: dois pedidos simultâneos não geram a mesma versão nem se sobrescrevem em silêncio
        n = (db.query(CourtReplayDuration).filter_by(court_id=court.id, version=row.version)
             .update({"version": row.version + 1, "requested_s": seconds, "state": "pending", "server_id": srv.id,
                      "requested_by": actor_id, "requested_at": now, "delivered_at": None, "applied_at": None, "error": None},
                     synchronize_session=False))
        if n != 1:
            raise err(409, "version_conflict", "Outra alteração foi feita ao mesmo tempo. Recarregue.")
        db.expire(row)
    new_version = db.get(CourtReplayDuration, court.id).version
    audit.record(db, actor_id, court.arena_id, "court.replay_duration.set", "court", court.id,
                 {"before": before, "after": {"requested": seconds, "version": new_version}, "serverId": srv.id})
    db.flush()
    return describe(db, court, now)


def record_observation(db: Session, court: Court, server: LocalServer, seconds: int, now=None) -> str:
    """Leitura do motor informada pelo agente. NÃO cria pedido, NÃO confirma e NÃO altera estado/versão de pedido existente."""
    now = now or utcnow()
    row = db.get(CourtReplayDuration, court.id)
    if row is None:
        db.add(CourtReplayDuration(court_id=court.id, arena_id=court.arena_id, server_id=server.id, version=0, requested_s=None,
                                   state="observed", requested_at=now, observed_s=seconds, observed_at=now))
        return "created"
    row.observed_s, row.observed_at = seconds, now
    return "updated"
