"""Intervalo mínimo entre acionamentos da botoeira, por quadra (0–30 s; 0 = desativado). Regras compartilhadas Portal/agente.

Vive em tabela PRÓPRIA (não toca duração do replay, molduras nem o cadastro de controladores). Só o AGENTE confirma 'applied', com o valor
LIDO de volta do arquivo de configuração do leitor; a central apenas pede. Aplicação sem reinício do leitor (ver docs)."""
from fastapi import HTTPException
from sqlalchemy.orm import Session

from . import audit
from .db import utcnow
from .models import (TRIGGER_INTERVAL_DEFAULT, TRIGGER_INTERVAL_MAX, Court, CourtSetting, CourtTriggerInterval, LocalServer)


def err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, **extra})


def valid(v) -> bool:
    return type(v) is int and 0 <= v <= TRIGGER_INTERVAL_MAX


def server_of(db: Session, court: Court) -> LocalServer | None:
    cs = db.get(CourtSetting, court.id)
    srv = db.get(LocalServer, cs.server_id) if cs and cs.server_id else None
    return srv if srv and srv.arena_id == court.arena_id and srv.status != "revoked" else None


def describe(db: Session, court: Court) -> dict:
    row = db.get(CourtTriggerInterval, court.id)
    srv = server_of(db, court)
    applied_ok = bool(row and row.state == "applied" and row.applied_version == row.version)
    state = "unverified" if row is None else ("observed" if row.requested_s is None else row.state)
    seconds = None if row is None else (row.observed_s if row.requested_s is None else row.requested_s)
    return {"courtId": court.id, "label": court.label, "localCourtKey": court.local_court_key, "min": 0, "max": TRIGGER_INTERVAL_MAX,
            "defaultS": TRIGGER_INTERVAL_DEFAULT, "seconds": seconds, "state": state, "version": row.version if row else 0, "linked": srv is not None,
            "appliedS": row.applied_s if applied_ok else None, "appliedAt": row.applied_at.isoformat() + "Z" if applied_ok and row.applied_at else None,
            "observedS": row.observed_s if row else None, "drift": bool(applied_ok and row.observed_s is not None and row.observed_s != row.applied_s),
            "error": row.error if row and row.state == "failed" else None,
            "note": "Vale para os próximos acionamentos após a confirmação da arena; não reinicia o leitor nem altera a duração do replay."}


def request_change(db: Session, court: Court, seconds, actor_id: str | None, expected_version: int | None = None) -> dict:
    if not valid(seconds):
        raise err(422, "invalid_interval", f"Informe um número inteiro de 0 a {TRIGGER_INTERVAL_MAX} segundos (0 desativa o bloqueio).")
    srv = server_of(db, court)
    if not srv:
        raise err(409, "court_not_linked", "Esta quadra ainda não está vinculada a um servidor local ativo.")
    if court.status != "active":
        raise err(409, "court_inactive", "A quadra precisa estar ativa.")
    row = db.get(CourtTriggerInterval, court.id)
    if expected_version is not None and expected_version != (row.version if row else 0):
        raise err(409, "version_conflict", "A configuração mudou desde que você abriu a tela. Recarregue.", currentVersion=row.version if row else 0)
    now = utcnow()
    before = {"requested": row.requested_s if row else None, "state": row.state if row else "unverified", "version": row.version if row else 0}
    if row and row.requested_s == seconds and row.state in ("pending", "delivered", "applied") and row.server_id == srv.id:
        return {**describe(db, court), "unchanged": True}
    if row is None:
        db.add(CourtTriggerInterval(court_id=court.id, arena_id=court.arena_id, server_id=srv.id, version=1, requested_s=seconds, state="pending",
                                    requested_by=actor_id, requested_at=now))
        try:
            db.flush()
        except Exception:
            db.rollback()
            raise err(409, "version_conflict", "Outra alteração foi feita ao mesmo tempo. Recarregue.")
    else:
        n = (db.query(CourtTriggerInterval).filter_by(court_id=court.id, version=row.version)
             .update({"version": row.version + 1, "requested_s": seconds, "state": "pending", "server_id": srv.id, "requested_by": actor_id,
                      "requested_at": now, "delivered_at": None, "applied_at": None, "error": None}, synchronize_session=False))
        if n != 1:
            raise err(409, "version_conflict", "Outra alteração foi feita ao mesmo tempo. Recarregue.")
        db.expire(row)
    audit.record(db, actor_id, court.arena_id, "court.trigger_interval.set", "court", court.id,
                 {"before": before, "after": {"requested": seconds, "version": db.get(CourtTriggerInterval, court.id).version}, "serverId": srv.id})
    db.flush()
    return describe(db, court)


def record_observation(db: Session, court: Court, server: LocalServer, seconds: int) -> None:
    row, now = db.get(CourtTriggerInterval, court.id), utcnow()
    if row is None:
        db.add(CourtTriggerInterval(court_id=court.id, arena_id=court.arena_id, server_id=server.id, version=0, requested_s=None, state="observed",
                                    requested_at=now, observed_s=seconds, observed_at=now))
    else:
        row.observed_s, row.observed_at = seconds, now
