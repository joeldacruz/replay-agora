"""CLI ÚNICO e isolado de sincronização da arena (um ciclo por execução; timer systemd). Passos independentes, sempre na ordem:

    frames            molduras base/derivadas por quadra → cache local privado + recibo real  (sponsor_frame_sync)
    trigger-interval  intervalo mínimo entre acionamentos → `trigger-intervals.json` com leitura de volta + recibo  (trigger_interval_sync)
    test-clip         (opcional) vídeo de teste privado com segmentos reais do buffer, pedido pelo Portal  (private_test_clip)

    python -m replay_agent.arena_sync --config /etc/replayagora/arena-sync.json [--dry-run] [--only frames|trigger-interval]

Isolamento: NÃO importa/inicia AgentService, captura, FFmpeg, relay, serial/Arduino nem botoeiras; nunca reinicia serviços. Usa o mesmo
CentralClient (Bearer + HMAC + epoch). Falha de rede/central deixa tudo como está (exit 0); cada quadra e cada passo falham isoladamente.
Saídas: 0 ok · 65 identidade · 70 erro · 77 credencial recusada · 78 configuração inválida.
`--dry-run`: só leitura (baixa nada, grava nada, sem recibos).
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

from . import private_test_clip as ptc, sponsor_frame_sync as sfs, trigger_interval_sync as tis
from .client import CentralClient, CentralRejected, CentralUnavailable, make_http
from .creds import CredentialStore

EXIT_OK, EXIT_IDENTITY, EXIT_ERROR, EXIT_CREDENTIAL, EXIT_CONFIG = 0, 65, 70, 77, 78
STEPS = ("frames", "trigger-interval", "test-clip")
_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}\Z")
_NODE = re.compile(r"^[A-Za-z0-9_.\-]{4,64}\Z")


class ConfigError(ValueError):
    pass


def load_config(path) -> dict:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError("configuração ilegível") from exc
    if not isinstance(raw, dict):
        raise ConfigError("configuração inválida")
    c = raw.get("central") or {}
    base = c.get("base_url", "")
    if not isinstance(base, str) or not re.match(r"^(https://|http://(127\.0\.0\.1|localhost)([:/]|$))", base):
        raise ConfigError("central.base_url deve usar https:// (http só para localhost)")
    if not isinstance(c.get("node_id"), str) or not _NODE.match(c["node_id"]):
        raise ConfigError("central.node_id inválido")
    for key in ("credentials_file",):
        if not isinstance(c.get(key), str) or not os.path.isabs(c[key]):
            raise ConfigError(f"central.{key} deve ser caminho absoluto")
    for key in ("ca_file", "client_cert", "client_key"):
        if c.get(key) is not None and (not isinstance(c[key], str) or not os.path.isabs(c[key])):
            raise ConfigError(f"central.{key} deve ser caminho absoluto")
    if not isinstance(raw.get("arenaId"), str) or not _ID.match(raw["arenaId"]):
        raise ConfigError("arenaId ausente ou inválido")                       # identidade FIXADA na instalação: a central não escolhe
    for key in ("stateDir", "triggerConfig"):
        if not isinstance(raw.get(key), str) or not os.path.isabs(raw[key]):
            raise ConfigError(f"{key} deve ser caminho absoluto")
    courts = raw.get("courts", list(sfs.COURT_KEYS))
    if not isinstance(courts, list) or not courts or len(set(courts)) != len(courts) or any(k not in sfs.COURT_KEYS for k in courts):
        raise ConfigError("courts deve listar QUADRA_01/QUADRA_02 sem repetição")
    tc = raw.get("testClip")                                                       # opcional: só quem tem buffer configurado atende testes reais
    if tc is not None:
        if not isinstance(tc, dict) or not isinstance(tc.get("workDir"), str) or not os.path.isabs(tc["workDir"]) or not isinstance(tc.get("courts"), dict):
            raise ConfigError("testClip inválido (workDir absoluto e courts)")
        for k, v in tc["courts"].items():
            if k not in sfs.COURT_KEYS or not isinstance(v, dict) or not os.path.isabs(str(v.get("bufferDir", ""))) or v.get("angle", 0) not in (0, 90, 180, 270) \
                    or not isinstance(v.get("segmentSeconds", 2), (int, float)) or not 0.5 <= v.get("segmentSeconds", 2) <= 30 or "/" in str(v.get("glob", "*.mp4")):
                raise ConfigError(f"testClip.courts.{k} inválido")
    return {"central": c, "arenaId": raw["arenaId"], "stateDir": raw["stateDir"], "triggerConfig": raw["triggerConfig"], "courts": courts, "testClip": tc}


def clean(text, secrets=()) -> str:
    out = str(text)
    for sec in secrets:
        out = out.replace(sec, "***")
    out = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", out)
    out = re.sub(r"rag_[A-Za-z0-9_-]{6,}", "rag_***", out)
    out = re.sub(r"(?i)(rtsps?|https?)://[^\s'\"@/]+@", r"\1://***@", out)
    return out[:300]


class Log:
    def __init__(self, stream, secrets=()):
        self.stream, self.secrets = stream, list(secrets)

    def __call__(self, level: str, event: str, **fields):
        row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "level": level, "event": event,
               **{k: (clean(v, self.secrets) if isinstance(v, str) else v) for k, v in fields.items()}}
        self.stream.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        self.stream.flush()


def _private_dir(path: str) -> Path:
    p = Path(path)
    if p.is_symlink():
        raise ConfigError("stateDir não pode ser link simbólico")
    if not p.is_dir():
        raise ConfigError("stateDir inexistente (crie com modo 0700)")
    if p.stat().st_mode & 0o077:
        raise ConfigError("stateDir deve ser privado (0700)")
    return p


def run_frames(client, cfg, state: Path, log, dry_run: bool) -> None:
    for court in cfg["courts"]:                                                   # cada quadra isolada: falha de uma não afeta a outra
        try:
            if dry_run:
                m = sfs.validate_manifest(client.call("GET", f"/remote/vibe-schedule/{court}"), court, cfg["arenaId"])
                sel = sfs.select(m, sfs.sv.local_today())
                log("info", "simulacao_frames", court=court, revision=m["revision"][:12], needed=len(sfs._needed(m)),
                    selection=None if not sel else {k: sel[k] for k in ("frameId", "source", "adsSource")})
            else:
                rep = sfs.sync_court(client, state, court, expected_arena_id=cfg["arenaId"])
                log("warn" if rep.get("error") else "info", "frames", court=court, **{k: rep.get(k) for k in ("offline", "downloaded", "switched", "receipt", "error", "revision")})
        except sfs.FrameSyncError as exc:
            log("warn", "frames_recusado", court=court, error=str(exc))
        except CentralRejected as exc:
            log("warn", "frames_central_recusou", court=court, status=exc.status, error=str(exc.detail))


def run_trigger_interval(client, cfg, log, dry_run: bool) -> None:
    rep = tis.sync_once(client, cfg["triggerConfig"], dry_run=dry_run)
    log("warn" if rep["failed"] else "info", "simulacao_intervalo" if dry_run else "intervalo", applied=rep["applied"], failed=rep["failed"], observed=rep["observed"])


def run_test_clip(client, cfg, log, dry_run: bool) -> None:
    tc = cfg.get("testClip")
    if not tc:
        log("info", "test_clip_nao_configurado")
        return
    if dry_run:
        log("info", "simulacao_test_clip", courts=sorted(tc["courts"]))                # simulação não consome tarefas
        return
    work = Path(tc["workDir"])
    if work.is_symlink() or not work.is_dir() or work.stat().st_mode & 0o077:
        raise sfs.FrameSyncError("testClip.workDir deve ser privado (0700)")
    task = client.call("GET", "/remote/tasks/next?kinds=ad_test_clip")
    if not task:
        return
    res = ptc.run_task(client, task, tc["courts"], work_root=work)
    log("info" if res.get("ok") else "warn", "test_clip", **{k: v for k, v in res.items()})


def main(argv=None, *, http=None, out=None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(prog="replay_agent.arena_sync")
    ap.add_argument("--config", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", choices=STEPS)
    args = ap.parse_args(argv)
    log = Log(out)
    try:
        cfg = load_config(args.config)
        state = _private_dir(cfg["stateDir"])
        cred_path = Path(cfg["central"]["credentials_file"])
        if cred_path.exists() and cred_path.stat().st_mode & 0o077:
            raise ConfigError("arquivo de credenciais deve ter modo 0600")
        creds = CredentialStore(cred_path).load()
        if not creds or not isinstance(creds.get("token"), str) or not creds["token"]:
            raise ConfigError("credenciais ausentes")
    except ConfigError as exc:
        log("error", "config_invalida", error=str(exc))
        return EXIT_CONFIG
    log.secrets = [v for k, v in creds.items() if k in ("token", "signingKey") and isinstance(v, str) and len(v) >= 6]
    lock = (state / ".arena-sync.run.lock").open("a+b")
    try:
        os.fchmod(lock.fileno(), 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("info", "ja_em_execucao")
            return EXIT_OK
        c = cfg["central"]
        if http is None:
            cert = (c["client_cert"], c["client_key"]) if c.get("client_cert") and c.get("client_key") else None
            http = make_http(c["base_url"], cert, c.get("ca_file"))
        client = CentralClient(http, creds["token"], c["node_id"], creds.get("signingKey"))
        steps = [args.only] if args.only else list(STEPS)
        code = EXIT_OK
        for step in steps:                                                         # passos isolados entre si
            try:
                if step == "frames":
                    run_frames(client, cfg, state, log, args.dry_run)
                elif step == "trigger-interval":
                    run_trigger_interval(client, cfg, log, args.dry_run)
                else:
                    run_test_clip(client, cfg, log, args.dry_run)
            except CentralUnavailable as exc:
                log("warn", "central_indisponivel", step=step, error=str(exc))         # operação segue do cache/arquivos atuais
            except CentralRejected as exc:
                if exc.status in (401, 403, 409):
                    log("error", "credencial_recusada", step=step, status=exc.status, error=str(exc.detail))
                    return EXIT_CREDENTIAL
                log("error", "central_recusou", step=step, status=exc.status, error=str(exc.detail))
                code = EXIT_ERROR
            except sfs.FrameSyncError as exc:
                log("error", "cache_invalido", step=step, error=str(exc))
                code = EXIT_CONFIG
            except Exception as exc:
                log("error", "erro_inesperado", step=step, type=type(exc).__name__, error=str(exc))
                code = EXIT_ERROR
        return code
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
