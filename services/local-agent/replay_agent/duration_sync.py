"""Sincronizador EXCLUSIVO da duração dos replays por quadra (um ciclo por execução; agendado por timer systemd).

    python -m replay_agent.duration_sync --config /etc/replayagora/duration-sync.json [--dry-run]

Isolamento: NÃO importa nem inicia AgentService, captura, FFmpeg, renderização, relay, serial/Arduino ou botoeiras. Usa o
mesmo CentralClient (Bearer + HMAC + anti-replay + epoch) e só os endpoints `/remote/replay-duration*`. A ferramenta local é
chamada com argv fixo, sem shell, por `ReplayTempoTool`. Falha de rede nunca toca os motores.

Códigos de saída: 0 ok / central indisponível (tenta no próximo ciclo) / já em execução; 65 identidade divergente;
70 erro inesperado; 77 credencial recusada; 78 configuração inválida.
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

from .client import CentralClient, CentralRejected, CentralUnavailable, make_http
from .creds import CredentialStore
from .legacy_replay_duration import COURT_NUMBERS, PrivilegedHelperTool, ReplayTempoTool, plan_once, sync_once

EXIT_OK, EXIT_IDENTITY, EXIT_ERROR, EXIT_CREDENTIAL, EXIT_CONFIG = 0, 65, 70, 77, 78
_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}\Z")
_KEY = re.compile(r"^[A-Za-z0-9_]{1,40}\Z")
_NODE = re.compile(r"^[A-Za-z0-9_.\-]{4,64}\Z")


class ConfigError(ValueError):
    pass


def load_config(path) -> dict:
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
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
    for key in ("serverId", "arenaId"):                                # identidade FIXADA na instalação: a central não escolhe
        if not isinstance(raw.get(key), str) or not _ID.match(raw[key]):
            raise ConfigError(f"{key} ausente ou inválido")
    if not isinstance(raw.get("stateDir"), str) or not os.path.isabs(raw["stateDir"]):
        raise ConfigError("stateDir deve ser caminho absoluto")
    tool = raw.get("tool") or {}
    if not isinstance(tool.get("path"), str) or not os.path.isabs(tool["path"]):
        raise ConfigError("tool.path deve ser caminho absoluto")
    if tool.get("sudo") is not None and (not isinstance(tool["sudo"], str) or not os.path.isabs(tool["sudo"])):
        raise ConfigError("tool.sudo deve ser caminho absoluto")
    if tool.get("kind", "legacy") not in ("legacy", "helper"):
        raise ConfigError("tool.kind deve ser 'legacy' ou 'helper'")
    courts = raw.get("courts", COURT_NUMBERS)
    if (not isinstance(courts, dict) or not courts or len(courts) > 2
            or any(not isinstance(k, str) or not _KEY.match(k) or v not in ("01", "02") for k, v in courts.items())
            or len(set(courts.values())) != len(courts)):
        raise ConfigError("courts deve mapear chaves locais para '01'/'02' sem repetição")
    return {"central": c, "serverId": raw["serverId"], "arenaId": raw["arenaId"], "stateDir": raw["stateDir"],
            "tool": tool, "courts": courts}


def _secrets(creds: dict | None) -> list[str]:
    return [v for k, v in (creds or {}).items() if k in ("token", "signingKey") and isinstance(v, str) and len(v) >= 6]


def clean(text, secrets=()) -> str:
    """Remove credenciais conhecidas e padrões comuns antes de escrever em log."""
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
        raise ConfigError("stateDir inexistente (crie com StateDirectory=/modo 0700)")
    if p.stat().st_mode & 0o077:
        raise ConfigError("stateDir deve ser privado (0700)")
    return p


def main(argv=None, *, http=None, tool=None, out=None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(prog="replay_agent.duration_sync")
    ap.add_argument("--config", required=True)
    ap.add_argument("--dry-run", action="store_true", help="simulação: só leitura; sem --set, sem relatórios, sem recibos")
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
    log.secrets = _secrets(creds)

    # Um único ciclo por vez (timer + execução manual): trava não bloqueante; quem perde sai sem fazer nada.
    lock = (state / ".duration-sync.run.lock").open("a+b")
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
        if tool is None:
            t = cfg["tool"]
            if t.get("kind", "legacy") == "helper":        # auxiliar privilegiado mínimo (padrão de produção)
                tool = PrivilegedHelperTool(t["path"], t.get("python", "/usr/bin/python3"), sudo=t.get("sudo", "/usr/bin/sudo"))
            else:
                tool = ReplayTempoTool(t["path"], t.get("python", "/usr/bin/python3"), sudo=t.get("sudo"))
        kw = dict(expected_server_id=cfg["serverId"], expected_arena_id=cfg["arenaId"], court_numbers=cfg["courts"])
        try:
            if args.dry_run:
                for row in plan_once(client, tool, **kw):
                    log("info", "simulacao", **row)
                log("info", "simulacao_concluida", writes=0)
            else:
                for row in sync_once(client, tool, state, **kw):
                    log("warn" if row.get("reported") is False or row.get("ok") is False else "info", "ciclo", **row)
            return EXIT_OK
        except CentralUnavailable as exc:
            log("warn", "central_indisponivel", error=str(exc))     # os motores seguem como estão; tenta no próximo ciclo
            return EXIT_OK
        except CentralRejected as exc:
            if exc.status in (401, 403, 409):
                log("error", "credencial_recusada", status=exc.status, error=str(exc.detail))
                return EXIT_CREDENTIAL
            log("error", "central_recusou", status=exc.status, error=str(exc.detail))
            return EXIT_ERROR
        except ValueError as exc:
            log("error", "identidade_ou_dados_invalidos", error=str(exc))
            return EXIT_IDENTITY
        except Exception as exc:                                    # nunca vaza traceback com dados sensíveis
            log("error", "erro_inesperado", type=type(exc).__name__, error=str(exc))
            return EXIT_ERROR
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
