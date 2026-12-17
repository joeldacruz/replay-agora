"""Agenda de molduras por quadra, apenas QUADRA_01/QUADRA_02.

Evolucao aditiva do piloto da Quadra 02. Nao toca no motor de replay.
Arquivos distintos e private storage: quadra01.json / quadra02.json.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import audit, framing, storage
from ..db import get_db, utcnow
from ..deps import Auth, platform_auth
from ..models import Court, CourtSetting, Frame, FrameVersion, LocalServer
from .agent import bound
from .vibe_schedule_rules import TZ, normalize, select_frame

BASE = Path('/srv/projetos/replay-agora-novo-stage/var/vibe-schedule')
COURT_FILES = {'QUADRA_01': 'quadra01.json', 'QUADRA_02': 'quadra02.json'}
portal_router = APIRouter(prefix='/api/platform', tags=['vibe-schedule-portal'])
agent_router = APIRouter(prefix='/api/agent/v1/remote', tags=['vibe-schedule-agent'])


class SaveIn(BaseModel):
    enabled: bool
    defaultFrameId: str | None = None
    slots: list[dict]
    expectedRevision: str


def _court(db: Session, court_id: str) -> Court:
    c = db.get(Court, court_id)
    if not c or c.local_court_key not in COURT_FILES or c.status != 'active':
        raise HTTPException(404, 'Quadra 01/02 ativa não encontrada')
    return c


def _agent_court(db: Session, ag, court_key: str) -> Court:
    if court_key not in COURT_FILES:
        raise HTTPException(404, 'quadra fora do piloto')
    server = db.query(LocalServer).filter_by(agent_id=ag.id).first()
    if not server or server.status != 'active' or server.arena_id != ag.arena_id:
        raise HTTPException(404, 'agente sem servidor ativo')
    c = (db.query(Court).join(CourtSetting, Court.id == CourtSetting.court_id)
         .filter(Court.arena_id == server.arena_id,
                 Court.local_court_key == court_key,
                 Court.status == 'active',
                 CourtSetting.server_id == server.id).first())
    if not c:
        raise HTTPException(404, 'quadra não vinculada ao servidor autenticado')
    return c


def _read(court: Court):
    path = BASE / COURT_FILES[court.local_court_key]
    if BASE.is_symlink():        # o PUT já recusa pasta-link; a leitura agora também (não segue link para fora da pasta protegida)
        raise HTTPException(503, 'pasta de agendas insegura')
    if path.is_symlink():
        raise HTTPException(503, 'arquivo de agenda inválido')
    if not path.exists():
        return {'enabled': False, 'defaultFrameId': None, 'slots': []}, 'new'
    if path.stat().st_mode & 0o077:
        raise HTTPException(503, 'permissão insegura na agenda')
    try:
        raw = path.read_bytes()
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        raise HTTPException(503, 'agenda persistida inválida') from None
    if data.get('arenaId') != court.arena_id or data.get('courtId') != court.id:
        raise HTTPException(409, 'agenda pertence a outra quadra ou arena')
    try:
        normalized = normalize(data)
    except ValueError:
        raise HTTPException(503, 'agenda persistida inconsistente') from None
    return normalized, hashlib.sha256(raw).hexdigest()


def _frame(db, court, fid):
    f = db.get(Frame, fid)
    if (not f or f.deleted_at or not f.available or f.arena_id != court.arena_id
            or f.orientation != 'vertical' or f.court_id not in (None, court.id)):
        raise HTTPException(422, 'moldura indisponível para esta quadra')
    v = db.get(FrameVersion, f.current_version_id) if f.current_version_id else None
    if not v or v.arena_id != court.arena_id or v.frame_id != f.id or (v.width, v.height) != (1080, 1920):
        raise HTTPException(422, 'moldura precisa ser PNG vertical 1080×1920')
    if not re.fullmatch('[0-9a-f]{64}', v.sha256 or '') or not 33 <= v.bytes <= 16 * 1024 * 1024:
        raise HTTPException(422, 'versão de moldura inválida')
    try:
        layout = framing.validate_layout(json.loads(v.layout_json))
        window = framing.validate_window(json.loads(v.window_json), v.width, v.height)
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        raise HTTPException(422, 'composição inválida') from None
    return f, v, layout, window


def _manifest(db, court, schedule, revision, ads=False):
    ids = ({schedule['defaultFrameId']} if schedule['defaultFrameId'] else set())
    ids.update(slot['frameId'] for slot in schedule['slots'])
    frames = {}
    for fid in ids:
        f, v, layout, window = _frame(db, court, fid)
        frames[fid] = {'frameId': fid, 'name': f.name, 'versionId': v.id,
                       'version': v.version, 'sha256': v.sha256, 'bytes': v.bytes,
                       'width': v.width, 'height': v.height, 'out': '1080x1920',
                       'layout': layout, 'window': window}
    manifest = {'schema': 1, 'courtKey': court.local_court_key,
                'arenaId': court.arena_id, 'timezone': TZ,
                'revision': revision, **schedule, 'frames': frames}
    if ads:   # publicidade por camada (campo opcional; agentes antigos ignoram e usam a moldura-base)
        from .. import ad_service
        ad_service.attach_ads(db, court, manifest)
    return manifest


@portal_router.get('/courts/{court_id}/vibe-schedule')
def portal_get(court_id: str, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    c = _court(db, court_id)
    data, rev = _read(c)
    selected, source = select_frame(data)
    return {**data, 'courtKey': c.local_court_key, 'revision': rev,
            'timezone': TZ, 'selectedFrameId': selected, 'selectedSource': source}


@portal_router.put('/courts/{court_id}/vibe-schedule')
def portal_put(court_id: str, body: SaveIn, a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    c = _court(db, court_id)
    try:
        schedule = normalize(body.model_dump(exclude={'expectedRevision'}))
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    # Verifica todas as artes antes de alterar arquivo algum.
    _manifest(db, c, schedule, 'pending')
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if BASE.is_symlink() or BASE.stat().st_mode & 0o077:
        raise HTTPException(503, 'pasta de agenda sem proteção adequada')
    lock_path = BASE / '.lock'
    if lock_path.is_symlink():
        raise HTTPException(503, 'lock inválido')
    with lock_path.open('a+b') as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        current, revision = _read(c)
        if body.expectedRevision != revision:
            raise HTTPException(409, 'agenda mudou; atualize a página antes de salvar')
        if current['defaultFrameId'] and not schedule['defaultFrameId']:
            raise HTTPException(422, 'mantenha uma moldura padrão para desativar com segurança')
        record = {'arenaId': c.arena_id, 'courtId': c.id, **schedule,
                  'updatedAt': utcnow().isoformat() + 'Z'}
        data = json.dumps(record, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
        fd, name = tempfile.mkstemp(prefix='.agenda-', dir=BASE)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, BASE / COURT_FILES[c.local_court_key])
        finally:
            if os.path.exists(name): os.unlink(name)
        new_revision = hashlib.sha256(data).hexdigest()
    audit.record(db, a.user.id, c.arena_id, 'platform.vibe_schedule_saved', 'court', c.id,
                 {'courtKey': c.local_court_key, 'enabled': schedule['enabled'],
                  'slots': len(schedule['slots']), 'defaultFrameId': schedule['defaultFrameId'],
                  'revision': new_revision})
    db.commit()
    return {**schedule, 'courtKey': c.local_court_key,
            'revision': new_revision, 'timezone': TZ}


@agent_router.get('/vibe-schedule/{court_key}')
def agent_get(court_key: str, ag=Depends(bound), db: Session = Depends(get_db)):
    c = _agent_court(db, ag, court_key)
    data, rev = _read(c)
    manifest = _manifest(db, c, data, rev, ads=True)
    from .. import ad_service
    row = ad_service.sync_row(db, c)
    row.last_fetch_at = utcnow()                                 # prova de que o agente buscou (NÃO é confirmação de aplicação)
    manifest["syncRequestedAt"] = row.sync_requested_at.isoformat() + "Z" if row.sync_requested_at else None   # pedido manual: o agente reenvia o recibo
    db.commit()
    return manifest


@agent_router.get('/vibe-schedule/assets/{version_id}')
def agent_asset(version_id: str, ag=Depends(bound), db: Session = Depends(get_db)):
    server = db.query(LocalServer).filter_by(agent_id=ag.id).first()
    if not server or server.status != 'active' or server.arena_id != ag.arena_id:
        raise HTTPException(404, 'agente sem servidor ativo')
    courts = (db.query(Court).join(CourtSetting, Court.id == CourtSetting.court_id)
              .filter(Court.arena_id == server.arena_id,
                      Court.local_court_key.in_(list(COURT_FILES)),
                      Court.status == 'active',
                      CourtSetting.server_id == server.id).all())
    allowed, derived_ok = set(), set()
    from .. import ad_service
    for court in courts:
        data, rev = _read(court)
        manifest = _manifest(db, court, data, rev, ads=True)
        allowed.update(p['versionId'] for p in manifest['frames'].values())
        derived_ok |= ad_service.derived_ids_for_court(manifest)
    if version_id in derived_ok:
        from ..models import AdDerivedFrame
        d = db.get(AdDerivedFrame, version_id)
        if not d or d.arena_id != server.arena_id:
            raise HTTPException(404, 'arte não encontrada')
        raw = storage.path_for(d.storage_key).read_bytes()
        if len(raw) != d.bytes or hashlib.sha256(raw).hexdigest() != d.sha256:
            raise HTTPException(409, 'integridade da arte comprometida')
        return Response(raw, media_type='image/png', headers={
            'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})
    if version_id not in allowed:
        raise HTTPException(404, 'arte não pertence às agendas deste agente')
    v = db.get(FrameVersion, version_id)
    if not v or v.arena_id != server.arena_id:
        raise HTTPException(404, 'arte não encontrada')
    raw = storage.path_for(v.storage_key).read_bytes()
    if len(raw) != v.bytes or hashlib.sha256(raw).hexdigest() != v.sha256:
        raise HTTPException(409, 'integridade da arte comprometida')
    return Response(raw, media_type='image/png', headers={
        'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})

# PORTAL_VIBE_SCHEDULE_COMPACT_BULK_V1
# Mesmo calendario para todas as quadras atualmente homologadas para agenda (01 e 02).
# A API verifica todas as quadras/versoes antes de qualquer escrita e restaura os
# arquivos anteriores se alguma escrita ou auditoria falhar. Motores locais intactos.
class BulkScheduleIn(BaseModel):
    enabled: bool
    defaultFrameId: str | None = None
    slots: list[dict]
    expectedRevisions: dict[str, str]


@portal_router.put('/arenas/{arena_id}/vibe-schedules/bulk')
def portal_bulk_schedule(arena_id: str, body: BulkScheduleIn,
                         a: Auth = Depends(platform_auth), db: Session = Depends(get_db)):
    courts = (db.query(Court)
              .filter(Court.arena_id == arena_id,
                      Court.local_court_key.in_(list(COURT_FILES)),
                      Court.status == 'active')
              .all())
    if not courts:
        raise HTTPException(404, 'nenhuma quadra com agenda disponível nesta arena')
    if set(body.expectedRevisions) != {c.id for c in courts}:
        raise HTTPException(409, 'lista de quadras mudou; atualize o Portal')
    try:
        schedule = normalize({'enabled': body.enabled,
                              'defaultFrameId': body.defaultFrameId,
                              'slots': body.slots})
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    # Validar cada moldura em TODAS as quadras, antes de escrever qualquer agenda.
    for court in courts:
        _manifest(db, court, schedule, 'pending')
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if BASE.is_symlink() or BASE.stat().st_mode & 0o077:
        raise HTTPException(503, 'pasta de agendas insegura')
    lock_path = BASE / '.lock'
    if lock_path.is_symlink():
        raise HTTPException(503, 'lock inválido')
    with lock_path.open('a+b') as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        old_files = {}
        prepared = {}
        for court in courts:
            _, rev = _read(court)
            if rev != body.expectedRevisions[court.id]:
                raise HTTPException(409, 'uma agenda mudou; recarregue antes de salvar para todas')
            current, _ = _read(court)
            if current['defaultFrameId'] and not schedule['defaultFrameId']:
                raise HTTPException(422, 'mantenha uma moldura padrão para desativar com segurança')
            path = BASE / COURT_FILES[court.local_court_key]
            old_files[path] = path.read_bytes() if path.exists() else None
            record = {'arenaId': court.arena_id, 'courtId': court.id, **schedule,
                      'updatedAt': utcnow().isoformat() + 'Z'}
            raw = json.dumps(record, sort_keys=True, separators=(',', ':'),
                             ensure_ascii=False).encode()
            prepared[path] = raw
        temps = {}
        changed = []
        try:
            for path, raw in prepared.items():
                fd, name = tempfile.mkstemp(prefix='.agenda-bulk-', dir=BASE)
                temps[path] = name
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
            for path, name in temps.items():
                os.replace(name, path)
                changed.append(path)
            for court in courts:
                path = BASE / COURT_FILES[court.local_court_key]
                audit.record(db, a.user.id, court.arena_id,
                             'platform.vibe_schedule_saved_bulk', 'court', court.id,
                             {'courtKey': court.local_court_key,
                              'enabled': schedule['enabled'],
                              'slots': len(schedule['slots']),
                              'defaultFrameId': schedule['defaultFrameId'],
                              'revision': hashlib.sha256(prepared[path]).hexdigest()})
            db.commit()
        except BaseException:
            db.rollback()
            restore_errors = []
            for path in reversed(changed):
                try:
                    old = old_files[path]
                    if old is None:
                        path.unlink(missing_ok=True)
                    else:
                        fd, backup_name = tempfile.mkstemp(prefix='.agenda-restore-', dir=BASE)
                        os.fchmod(fd, 0o600)
                        with os.fdopen(fd, 'wb') as stream:
                            stream.write(old)
                            stream.flush()
                            os.fsync(stream.fileno())
                        os.replace(backup_name, path)
                except OSError as exc:
                    restore_errors.append(str(path.name) + ': ' + type(exc).__name__)
            if restore_errors:
                raise HTTPException(503, 'falha ao restaurar agendas: ' + ', '.join(restore_errors)) from None
            raise HTTPException(503, 'não foi possível salvar todas as agendas; arquivos restaurados') from None
        finally:
            for name in temps.values():
                if os.path.exists(name):
                    os.unlink(name)
    return {'updatedCourts': [c.local_court_key for c in courts],
            'enabled': schedule['enabled'], 'slots': len(schedule['slots']),
            'timezone': TZ}
