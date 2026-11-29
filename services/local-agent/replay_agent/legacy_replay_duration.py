"""Aplicação da duração do replay (10/15/20/30 s) por quadra, usando a ferramenta JÁ INSTALADA no servidor da arena.

Fluxo (o agente sempre inicia a conexão; nenhuma porta é aberta):
  GET  /remote/replay-duration                       -> pedidos ainda não confirmados deste servidor
  [valida identidade, quadra e valor] -> `replay_tempo_quadras.py --set NN SEG` -> `--check` (lê de volta)
  POST /remote/replay-duration/{courtKey}/result     -> só com observedS lido do motor

Segurança: a API nunca envia comando, caminho ou argumentos; aqui o argv é montado LOCALMENTE a partir de uma lista fechada
(quadras '01'/'02', segundos 10/15/20/30), sem shell. Este módulo NÃO inicia AgentService, não toca em Arduino, câmeras,
buffers, botoeiras, serviços ou MP4 já gerados, e não reinicia nada (a ferramenta aplica no PRÓXIMO acionamento).
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

OPTIONS = (10, 15, 20, 30)
# Lista fechada: chave local da quadra na central -> número usado pela ferramenta instalada.
COURT_NUMBERS = {"QUADRA_01": "01", "QUADRA_02": "02", "REPLAY_01": "01", "REPLAY_02": "02"}
DEFAULT_TOOL = "/home/replayadmin/replay-tempo/replay_tempo_quadras.py"
_MAX_OUT = 64 * 1024


class ToolError(RuntimeError):
    """Falha da ferramenta local; a mensagem é segura para enviar à central (sem caminhos nem segredos)."""


class ReplayTempoTool:
    """Invólucro mínimo de `replay_tempo_quadras.py` (--set / --check). Sem shell, argv fixo, saída limitada."""

    def __init__(self, script: str = DEFAULT_TOOL, python: str = "/usr/bin/python3", timeout: float = 30.0):
        self.script, self.python, self.timeout = Path(script), python, timeout

    def _guard(self) -> None:
        p = self.script
        if p.is_symlink() or not p.is_file():
            raise ToolError("ferramenta de duração indisponível")
        if p.stat().st_mode & 0o022:
            raise ToolError("ferramenta de duração com permissão de escrita aberta; recusado")

    def _run(self, *args: str) -> str:
        self._guard()
        try:
            r = subprocess.run([self.python, str(self.script), *args], capture_output=True, text=True, timeout=self.timeout,
                               shell=False, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            raise ToolError("ferramenta de duração excedeu o tempo limite") from exc
        out = (r.stdout or "")[:_MAX_OUT]
        if r.returncode:
            raise ToolError(f"ferramenta recusou a operação (código {r.returncode})")
        return out

    def set(self, number: str, seconds: int) -> None:
        if number not in ("01", "02") or seconds not in OPTIONS or type(seconds) is not int:
            raise ToolError("argumentos fora da lista permitida")
        self._run("--set", number, str(seconds))

    def check(self, number: str) -> int:
        """Lê a duração vigente da quadra. Formato da saída ainda NÃO homologado: qualquer ambiguidade => erro (nunca chuta)."""
        if number not in ("01", "02"):
            raise ToolError("quadra fora da lista permitida")
        return parse_check(self._run("--check"), number)


_LINE = re.compile(r"(?i)\b(?:quadra|q|replay)[\s_\-]*0?([12])\b[^\n\d]{0,40}?\b(10|15|20|30)\b\s*(?:s|seg|segundos)?\b")


def parse_check(output: str, number: str) -> int:
    """Extrai a duração da quadra `number` ('01'|'02') da saída de `--check`. Exatamente um valor válido, senão ToolError."""
    try:
        data = json.loads(output)
    except ValueError:
        data = None
    if isinstance(data, dict):
        for key in (number, number.lstrip("0"), f"QUADRA_{number}", f"quadra{number}", f"Q{number}"):
            v = data.get(key)
            if isinstance(v, dict):
                v = v.get("seconds", v.get("segundos", v.get("duracao")))
            if type(v) is int and v in OPTIONS:
                return v
        raise ToolError("saída de --check não reconhecida")
    found = {int(m.group(2)) for m in _LINE.finditer(output) if m.group(1) == number.lstrip("0")}
    if len(found) != 1:
        raise ToolError("saída de --check não reconhecida")
    return found.pop()


def _private(root) -> Path:
    root = Path(root)
    if root.is_symlink():
        raise ValueError("pasta de recibos não pode ser link simbólico")
    p = root.resolve(strict=True)
    if not p.is_dir() or p.stat().st_mode & 0o077:
        raise ValueError("pasta de recibos deve ser privada (0700)")
    return p


def _load(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError("recibo não pode ser link simbólico")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".duracao-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _valid_item(item, court_numbers) -> tuple[str, int, int]:
    if not isinstance(item, dict) or set(item) != {"courtKey", "version", "seconds"}:
        raise ValueError("item inválido")
    key, version, seconds = item["courtKey"], item["version"], item["seconds"]
    if not isinstance(key, str) or key not in court_numbers:
        raise ValueError("quadra desconhecida neste servidor")
    if type(version) is not int or version < 1 or type(seconds) is not int or seconds not in OPTIONS:
        raise ValueError("versão ou duração inválida")
    return key, version, seconds


def sync_once(client, tool, state_dir, *, expected_server_id: str, expected_arena_id: str, court_numbers=None) -> list[dict]:
    """Um ciclo. Retorna um relatório por item. Idempotente e seguro para repetição/queda no meio.

    Recibo local por quadra (0600): última versão aplicada/relatada e se o relatório à central está pendente. Se a resposta à
    central se perder, o próximo ciclo reenvia o relatório SEM reexecutar --set.
    """
    numbers = court_numbers or COURT_NUMBERS
    root = _private(state_dir)
    reports: list[dict] = []
    with (root / ".duracao.lock").open("a+b") as lock:
        os.fchmod(lock.fileno(), 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        receipt_path = root / "duracao-replay.json"
        receipts = _load(receipt_path)
        # 1) relatórios que ficaram pendentes por falha de rede
        for key, rec in list(receipts.items()):
            if isinstance(rec, dict) and rec.get("unreported"):
                reports.append(_report(client, key, rec, receipts, receipt_path))
        # 2) novos pedidos
        resp = client.call("GET", "/remote/replay-duration")
        if not isinstance(resp, dict) or resp.get("serverId") != expected_server_id or resp.get("arenaId") != expected_arena_id:
            raise ValueError("resposta pertence a outro servidor/arena")
        items = resp.get("items")
        if not isinstance(items, list) or len(items) > 8:
            raise ValueError("lista de pedidos inválida")
        seen = set()
        for raw in items:
            try:
                key, version, seconds = _valid_item(raw, numbers)
            except ValueError as exc:
                reports.append({"courtKey": str(raw.get("courtKey")) if isinstance(raw, dict) else "?", "skipped": str(exc)})
                continue
            if key in seen:
                reports.append({"courtKey": key, "skipped": "pedido duplicado no mesmo ciclo"})
                continue
            seen.add(key)
            old = receipts.get(key) if isinstance(receipts.get(key), dict) else {}
            if old.get("version", 0) > version:
                reports.append({"courtKey": key, "skipped": "versão anterior à já tratada"})
                continue
            if old.get("version") == version and old.get("seconds") == seconds and not old.get("unreported"):
                # já aplicada e relatada, mas a central ainda oferece (resposta perdida): reenvia sem reaplicar
                old = {**old, "unreported": True}
                receipts[key] = old
                reports.append(_report(client, key, old, receipts, receipt_path))
                continue
            number = numbers[key]
            observed, error, ok = None, None, False
            try:
                try:
                    current = tool.check(number)
                except ToolError:
                    current = None
                if current != seconds:           # não reescreve configuração já correta
                    tool.set(number, seconds)
                observed = tool.check(number)    # confirmação efetiva lida do motor
                ok = observed == seconds
                if not ok:
                    error = "valor lido do motor difere do pedido"
            except ToolError as exc:
                error = str(exc)
            rec = {"version": version, "seconds": seconds, "ok": ok, "observed": observed, "error": error, "unreported": True}
            receipts[key] = rec
            _save(receipt_path, receipts)
            reports.append(_report(client, key, rec, receipts, receipt_path))
    return reports


def _report(client, key: str, rec: dict, receipts: dict, path: Path) -> dict:
    body = {"version": rec["version"], "requestedS": rec["seconds"], "ok": bool(rec["ok"]),
            "observedS": rec["observed"] if rec.get("observed") in OPTIONS else None,
            "error": None if rec["ok"] else (rec.get("error") or "falha")[:300]}
    out = {"courtKey": key, "version": rec["version"], "seconds": rec["seconds"], "ok": rec["ok"]}
    try:
        client.call("POST", f"/remote/replay-duration/{key}/result", json=body)
        rec["unreported"] = False
        out["reported"] = True
    except Exception as exc:                      # rede/central indisponível ou 409 de versão antiga
        status = getattr(exc, "status", None) or getattr(exc, "status_code", None)
        if status in (404, 409, 422):             # a central recusou definitivamente: não insistir
            rec["unreported"] = False
            out["reported"], out["rejected"] = False, status
        else:
            out["reported"] = False
    receipts[key] = rec
    _save(path, receipts)
    return out
