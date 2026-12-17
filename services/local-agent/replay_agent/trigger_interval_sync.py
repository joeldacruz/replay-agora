"""Aplicador do intervalo mínimo entre acionamentos: grava ATOMICAMENTE `trigger-intervals.json`, lê de volta e só então informa 'ok'.

Isolado: não toca serial/Arduino, leitor, motores, buffer nem duração do replay; o leitor recarrega o arquivo a quente (`botoeira_lockout`)
=> nenhuma reinicialização. Cada quadra é independente; versão obsoleta é descartada pela central. Erros sensíveis são redigidos."""
from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
from pathlib import Path

from . import botoeira_lockout as bl

_URL_CRED = re.compile(r"(rtsps?|https?)://[^\s'\"@/]+@")


class ApplyError(Exception):
    pass


def _read_raw(path: Path) -> dict:
    try:
        if path.is_symlink():
            raise ApplyError("arquivo de configuração não pode ser link simbólico")
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) and raw.get("schema") == 1 and isinstance(raw.get("intervals"), dict) else {"schema": 1, "intervals": {}}
    except FileNotFoundError:
        return {"schema": 1, "intervals": {}}
    except (OSError, ValueError):
        return {"schema": 1, "intervals": {}}                         # corrompido: reescreve só com valores válidos


def current(path) -> dict[str, int]:
    return bl.read_file(path) or {}


def apply_value(path, court_key: str, seconds: int) -> int:
    """Grava e devolve o valor LIDO DE VOLTA. Falha => levanta ApplyError e o arquivo anterior permanece intacto."""
    if court_key not in bl.COURTS or not bl.valid(seconds):
        raise ApplyError("quadra ou valor inválido")
    path = Path(path)
    if not path.parent.is_dir():
        raise ApplyError("pasta de configuração inexistente")
    lockp = path.parent / (path.name + ".lock")
    with lockp.open("a+b") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        raw = _read_raw(path)
        raw["intervals"] = {k: v for k, v in raw["intervals"].items() if k in bl.COURTS and bl.valid(v)}
        raw["intervals"][court_key] = seconds
        data = json.dumps(raw, sort_keys=True, indent=1).encode()
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
        try:
            os.fchmod(fd, 0o644)                                      # o leitor (outro usuário) precisa ler; sem segredos no arquivo
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except OSError as exc:
            raise ApplyError("não foi possível gravar a configuração") from exc
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    back = bl.read_file(path)
    if back is None or back.get(court_key) != seconds:
        raise ApplyError("valor lido de volta diverge do pedido")
    return back[court_key]


def sync_once(client, path, *, dry_run: bool = False) -> dict:
    """Um ciclo: pedidos pendentes → aplica → recibo; depois reporta os valores observados. Falha de rede não afeta o leitor."""
    rep = {"applied": [], "failed": [], "observed": 0, "dryRun": dry_run}
    got = client.call("GET", "/remote/trigger-interval" + ("?dryRun=true" if dry_run else ""))
    for it in (got or {}).get("items", []):
        key, ver, sec = it.get("courtKey"), it.get("version"), it.get("seconds")
        if key not in bl.COURTS or type(ver) is not int or not bl.valid(sec):
            rep["failed"].append({"courtKey": str(key)[:20], "error": "pedido inválido"})
            continue
        if dry_run:
            rep["applied"].append({"courtKey": key, "seconds": sec, "wouldApply": True})
            continue
        try:
            seen = apply_value(path, key, sec)
            body = {"version": ver, "requestedS": sec, "ok": True, "observedS": seen}
            rep["applied"].append({"courtKey": key, "seconds": seen})
        except ApplyError as exc:
            body = {"version": ver, "requestedS": sec, "ok": False, "observedS": current(path).get(key), "error": _URL_CRED.sub(r"\1://***@", str(exc))[:200]}
            rep["failed"].append({"courtKey": key, "error": body["error"]})
        client.call("POST", f"/remote/trigger-interval/{key}/result", json=body)
    if not dry_run:
        obs = [{"courtKey": k, "observedS": v} for k, v in sorted(current(path).items())]
        if obs:
            client.call("POST", "/remote/trigger-interval/observed", json={"items": obs})
            rep["observed"] = len(obs)
    return rep
