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
COURT_NUMBERS = {"QUADRA_01": "01", "QUADRA_02": "02"}      # local_court_key reais confirmados no banco da arena
DEFAULT_TOOL = "/home/replayadmin/replay-tempo/replay_tempo_quadras.py"
_MAX_OUT = 64 * 1024


class ToolError(RuntimeError):
    """Falha da ferramenta local; a mensagem é segura para enviar à central (sem caminhos nem segredos)."""


class ReplayTempoTool:
    """Invólucro mínimo de `replay_tempo_quadras.py` (--set / --check). Sem shell, argv fixo, saída limitada."""

    def __init__(self, script: str = DEFAULT_TOOL, python: str = "/usr/bin/python3", timeout: float = 30.0, sudo: str | None = None):
        # `sudo`: caminho do sudo (ex. /usr/bin/sudo) para executar a ferramenta como root via regra sudoers de comandos EXATOS.
        self.script, self.python, self.timeout = Path(script), python, timeout
        self.prefix = (sudo, "-n") if sudo else ()

    def _guard(self) -> None:
        p = self.script
        if p.is_symlink() or not p.is_file():
            raise ToolError("ferramenta de duração indisponível")
        if p.stat().st_mode & 0o022:
            raise ToolError("ferramenta de duração com permissão de escrita aberta; recusado")
        if self.prefix and p.stat().st_uid != 0:
            raise ToolError("com sudo a ferramenta deve pertencer ao root; recusado")

    def _run(self, *args: str) -> str:
        self._guard()
        try:
            r = subprocess.run([*self.prefix, self.python, str(self.script), *args], capture_output=True, text=True, timeout=self.timeout,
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


# Aceita rótulos "Q01", "Q01:", "Q01=15s", "Quadra 02: 20 segundos", "REPLAY_02 20" (mais de uma quadra por linha também).
_LINE = re.compile(r"(?i)(?<![A-Za-z0-9])(?:quadra|q|replay)[\s_\-]*0?([12])(?!\d)[^\n\d]{0,40}?(?<!\d)(10|15|20|30)(?!\d)")


class PrivilegedHelperTool:
    """Mesma interface (check/set) de ReplayTempoTool, mas delega ao auxiliar privilegiado mínimo
    (`deploy/libexec/replayagora_duration_helper.py`) via `sudo -n python3 -I -S <auxiliar> ARGS` (comandos EXATOS no sudoers).

    O auxiliar só entende `--check` e `--set NN SS`; nenhum shell, caminho ou argumento livre sai deste processo. O próprio
    auxiliar valida política/manifesto, abdica de root antes de tocar nos dados e grava atomicamente."""

    def __init__(self, helper: str, python: str = "/usr/bin/python3", timeout: float = 30.0, sudo: str | None = "/usr/bin/sudo",
                 trusted_uid: int = 0):
        self.helper, self.python, self.timeout, self.trusted_uid = Path(helper), python, timeout, trusted_uid
        self.prefix = (sudo, "-n") if sudo else ()

    def _guard(self) -> None:
        for p in (self.helper, self.helper.parent):
            if p.is_symlink() or not p.exists():
                raise ToolError("auxiliar de duração indisponível")
            st = p.stat()
            if st.st_uid != self.trusted_uid or st.st_mode & 0o022:
                raise ToolError("auxiliar de duração não é confiável (dono/permissões); recusado")
        if not self.helper.is_file():
            raise ToolError("auxiliar de duração indisponível")

    def _run(self, *args: str) -> str:
        self._guard()
        try:
            r = subprocess.run([*self.prefix, self.python, "-I", "-S", str(self.helper), *args], capture_output=True, text=True,
                               timeout=self.timeout, shell=False, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            raise ToolError("auxiliar de duração excedeu o tempo limite") from exc
        if r.returncode:
            detail = ""
            try:
                detail = str(json.loads((r.stderr or "")[:2000].strip().splitlines()[-1]).get("error", ""))[:120]
            except (ValueError, IndexError, AttributeError):
                pass
            raise ToolError(f"auxiliar recusou a operação (código {r.returncode})" + (f": {detail}" if detail else ""))
        return (r.stdout or "")[:_MAX_OUT]

    def set(self, number: str, seconds: int) -> None:
        if number not in ("01", "02") or type(seconds) is not int or seconds not in OPTIONS:
            raise ToolError("argumentos fora da lista permitida")
        data = parse_helper_output(self._run("--set", number, str(seconds)))
        item = data["courts"].get(number)
        if not isinstance(item, dict) or item.get("duration") != seconds or item.get("source") != "ok":
            raise ToolError("auxiliar não confirmou a gravação")

    def check(self, number: str) -> int:
        if number not in ("01", "02"):
            raise ToolError("quadra fora da lista permitida")
        return helper_duration(parse_helper_output(self._run("--check")), number)


def parse_helper_output(output: str) -> dict:
    try:
        data = json.loads(output)
    except ValueError as exc:
        raise ToolError("saída do auxiliar não reconhecida") from exc
    if (not isinstance(data, dict) or data.get("schema") != 1 or data.get("manifest") != "ok"
            or not isinstance(data.get("courts"), dict)):
        raise ToolError("saída do auxiliar não reconhecida")
    return data


def helper_duration(data: dict, number: str) -> int:
    """Confirma cada motor INDEPENDENTEMENTE: fonte íntegra, duração 10/15/20/30 e motor ativo."""
    item = data["courts"].get(number)
    if not isinstance(item, dict):
        raise ToolError("saída do auxiliar não reconhecida")
    if item.get("source") != "ok":
        raise ToolError("fonte de configuração não íntegra")
    value = item.get("duration")
    if type(value) is not int or value not in OPTIONS:
        raise ToolError("duração fora das opções 10/15/20/30")
    if item.get("engine") != "active":
        raise ToolError("motor da quadra inativo")
    return value


# Formato REAL de `--check` (uma linha por motor; os serviços de botoeira/buffer são ignorados — as duas quadras compartilham
# o Arduino e o replayagora-botoeira01.service, então 'replayagora-botoeira02.service: inactive' é esperado):
#   Q01: fonte íntegra | duração 15s | replay active
_REAL = re.compile(r"^\s*Q0([12])\s*:\s*fonte\s+(.+?)\s*\|\s*dura(?:ç|c)(?:ã|a)o\s+(\d{1,3})\s*s\s*\|\s*replay\s+(\S+)\s*$", re.I)


def _plain(text: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower().strip()


def parse_check(output: str, number: str) -> int:
    """Extrai a duração da quadra `number` ('01'|'02') da saída de `--check`, confirmando cada motor INDEPENDENTEMENTE.

    1) Formato real (linha `Qnn: fonte íntegra | duração NNs | replay active`): exige exatamente UMA linha da quadra
       (duplicada => ambígua), fonte íntegra, duração em 10/15/20/30 e replay `active`. Linhas de outra quadra, de serviços
       e `FASE:` não influenciam este resultado.
    2) Sem linhas no formato real: JSON ou rótulos genéricos (`Q01=15s`, `Quadra 02: 20 segundos`), com a mesma exigência de
       um único valor válido. Qualquer outra coisa => ToolError (nunca chuta).
    """
    lines = [m for m in (_REAL.match(l) for l in output.splitlines()) if m]
    if lines:
        mine = [m for m in lines if m.group(1) == number.lstrip("0")]
        if not mine:
            raise ToolError("saída de --check não reconhecida")
        if len(mine) != 1:
            raise ToolError("saída de --check ambígua: quadra repetida")
        _, fonte, secs, replay = mine[0].groups()
        if _plain(fonte) != "integra":
            raise ToolError("fonte de configuração não íntegra")
        if int(secs) not in OPTIONS:
            raise ToolError("duração fora das opções 10/15/20/30")
        if replay.lower() != "active":
            raise ToolError("motor da quadra inativo")
        return int(secs)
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


OBSERVE_EVERY_S = 6 * 3600


def plan_once(client, tool, *, expected_server_id: str, expected_arena_id: str, court_numbers=None) -> list[dict]:
    """SIMULAÇÃO (--dry-run): só leitura. Consulta a central sem marcar entrega, lê o motor e descreve o que faria.

    Não executa --set, não envia resultados/observações, não grava recibos e não registra prova de vida na central."""
    numbers = court_numbers or COURT_NUMBERS
    resp = client.call("GET", "/remote/replay-duration?dryRun=true")
    if not isinstance(resp, dict) or resp.get("serverId") != expected_server_id or resp.get("arenaId") != expected_arena_id:
        raise ValueError("resposta pertence a outro servidor/arena")
    items = resp.get("items")
    if not isinstance(items, list) or len(items) > 8:
        raise ValueError("lista de pedidos inválida")
    plan = []
    for raw in items:
        try:
            key, version, seconds = _valid_item(raw, numbers)
        except ValueError as exc:
            plan.append({"skipped": str(exc)})
            continue
        try:
            current = tool.check(numbers[key])
        except ToolError as exc:
            plan.append({"courtKey": key, "version": version, "seconds": seconds, "action": "tool_unavailable", "error": str(exc)})
            continue
        plan.append({"courtKey": key, "version": version, "seconds": seconds, "current": current,
                     "action": "already_equal_would_confirm" if current == seconds else "would_set"})
    reads = {}
    for key, number in numbers.items():
        try:
            reads[key] = tool.check(number)
        except ToolError as exc:
            reads[key] = f"erro: {exc}"
    plan.append({"engineRead": reads, "writes": 0})
    return plan


def sync_once(client, tool, state_dir, *, expected_server_id: str, expected_arena_id: str, court_numbers=None, now=None) -> list[dict]:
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
        ident = {"serverId": expected_server_id, "arenaId": expected_arena_id}
        if receipts.get("_identity") not in (None, ident):
            raise ValueError("recibos locais pertencem a outro servidor/arena")
        # 1) a central é consultada PRIMEIRO e sua identidade validada antes de qualquer relatório ou escrita no motor
        resp = client.call("GET", "/remote/replay-duration")
        if not isinstance(resp, dict) or resp.get("serverId") != expected_server_id or resp.get("arenaId") != expected_arena_id:
            raise ValueError("resposta pertence a outro servidor/arena")
        items = resp.get("items")
        if not isinstance(items, list) or len(items) > 8:
            raise ValueError("lista de pedidos inválida")
        if receipts.get("_identity") is None:
            receipts["_identity"] = ident
            _save(receipt_path, receipts)
        # 2) relatórios que ficaram pendentes por falha de rede
        for key, rec in list(receipts.items()):
            if isinstance(rec, dict) and rec.get("unreported") and key in numbers:
                reports.append(_report(client, key, rec, receipts, receipt_path))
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
        reports.extend(_observe(client, tool, numbers, receipts, receipt_path, now))
    return reports


def _observe(client, tool, numbers: dict, receipts: dict, path: Path, now=None) -> list[dict]:
    """Informa à central o valor que o motor TEM hoje (reconciliação inicial e deriva). Não é confirmação de pedido."""
    import time
    ts = now if now is not None else time.time()
    last = receipts.get("_observed") if isinstance(receipts.get("_observed"), dict) else {}
    cache, items = {}, []
    for key, number in numbers.items():
        if number not in cache:
            try:
                cache[number] = tool.check(number)
            except ToolError:
                cache[number] = None
        value = cache[number]
        prev = last.get(key) if isinstance(last.get(key), dict) else {}
        if type(value) is int and value in OPTIONS and (prev.get("s") != value or ts - prev.get("t", 0) >= OBSERVE_EVERY_S):
            items.append({"courtKey": key, "observedS": value})
    if not items:
        return []
    try:
        resp = client.call("POST", "/remote/replay-duration/observed", json={"items": items[:8]})
    except Exception:
        return [{"observed": [i["courtKey"] for i in items], "reported": False}]
    for it in items[:8]:
        last[it["courtKey"]] = {"s": it["observedS"], "t": ts}
    receipts["_observed"] = last
    _save(path, receipts)
    return [{"observed": [i["courtKey"] for i in items[:8]], "reported": True,
             "accepted": (resp or {}).get("accepted", []) if isinstance(resp, dict) else []}]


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
