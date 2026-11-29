"""Sincronizador exclusivo de duração (CLI): API real + banco descartável + ferramenta local SIMULADA.

Nada aqui inicia AgentService, serviços, timers, câmeras, Arduino ou acionamentos; a "ferramenta" é um script de teste."""
import io
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from app.db import SessionLocal, utcnow
from app.models import ArenaAgent, Court, CourtReplayDuration, CourtSetting, LocalServer
from replay_agent import duration_sync as ds
from replay_agent.client import CentralClient
from replay_agent.legacy_replay_duration import ReplayTempoTool
from replay_agent.simulator import FaultyHttp

BASE = "/api/agent/v1"
SCRIPT = '''import sys, json, pathlib
here = pathlib.Path(__file__).parent
(here / "argv.log").open("a").write(json.dumps(sys.argv[1:]) + "\\n")
st = here / "state.json"
d = json.loads(st.read_text()) if st.exists() else {"01": 15, "02": 20}
mode = json.loads((here / "mode.json").read_text()) if (here / "mode.json").exists() else {}
if sys.argv[1] == "--set":
    d[sys.argv[2]] = int(sys.argv[3]); st.write_text(json.dumps(d))
elif sys.argv[1] == "--check":
    print("=== VERIFICACAO DURACAO DOS REPLAYS ===")
    print("FASE: active")
    for n in ("01", "02"):
        print("Q%s: fonte íntegra | duração %ds | replay %s" % (n, d[n], "inactive" if n in mode.get("inactive", []) else "active"))
    print("replayagora-botoeira01.service: active")
    print("replayagora-botoeira02.service: inactive")
'''


class Rig:
    pass


@pytest.fixture
def rig(client, world, H, tmp_path):
    node = "node-A-0001"
    assert client.post(f"{BASE}/register", headers={"Authorization": f"Bearer {world.A.token}", "X-Agent-Node": node},
                       json={"nodeId": node, "hostname": "replayagora-srv01", "courts": []}).status_code == 200
    db = SessionLocal()
    ag = db.query(ArenaAgent).filter_by(arena_id=world.A.id).one()
    srv = LocalServer(arena_id=world.A.id, name="replayagora-srv01", agent_id=ag.id)
    db.add(srv)
    db.flush()
    ids = {}
    for c in db.query(Court).filter_by(arena_id=world.A.id).all():
        c.local_court_key = f"QUADRA_{c.number:02d}"
        db.add(CourtSetting(court_id=c.id, arena_id=world.A.id, server_id=srv.id))
        ids[c.number] = c.id
    db.commit()
    r = Rig()
    r.srv, r.ids, r.aid, r.client, r.world = srv.id, ids, world.A.id, client, world
    r.gestor = H("a_admin_arena")
    r.root = tmp_path
    r.tooldir = tmp_path / "tool"
    r.tooldir.mkdir()
    r.script = r.tooldir / "replay_tempo_quadras.py"
    r.script.write_text(SCRIPT)
    os.chmod(r.script, 0o755)
    r.state = tmp_path / "estado"
    r.state.mkdir(mode=0o700)
    r.creds = tmp_path / "credentials.json"
    r.creds.write_text(json.dumps({"token": world.A.token, "signingKey": None}))
    os.chmod(r.creds, 0o600)
    r.cfg_path = tmp_path / "duration-sync.json"
    r.cfg = {"central": {"base_url": "https://central.test", "node_id": node, "credentials_file": str(r.creds)},
             "serverId": srv.id, "arenaId": world.A.id, "stateDir": str(r.state),
             "tool": {"path": str(r.script), "python": sys.executable}, "courts": {"QUADRA_01": "01", "QUADRA_02": "02"}}
    r.write_cfg = lambda: r.cfg_path.write_text(json.dumps(r.cfg))
    r.write_cfg()
    r.http = FaultyHttp(client)
    r.node = node

    def run(*extra, tool=None, http=None):
        out = io.StringIO()
        code = ds.main(["--config", str(r.cfg_path), *extra], http=http or r.http,
                       tool=tool or ReplayTempoTool(str(r.script), sys.executable), out=out)
        return code, [json.loads(l) for l in out.getvalue().splitlines()], out.getvalue()
    r.run = run
    r.argv = lambda: [json.loads(l) for l in (r.tooldir / "argv.log").read_text().splitlines()] if (r.tooldir / "argv.log").exists() else []
    r.sets = lambda: [a for a in r.argv() if a[0] == "--set"]
    r.put = lambda n, s: client.put(f"/api/arena/{r.aid}/courts/{ids[n]}/replay-duration", headers=r.gestor, json={"seconds": s})
    r.view = lambda n: client.get(f"/api/arena/{r.aid}/courts/{ids[n]}/replay-duration", headers=r.gestor).json()
    return r


def settings(r):
    db = SessionLocal()
    try:
        return {n: (cs.pre_s, cs.post_s, cs.row_version, cs.server_id) for n, cid in r.ids.items() for cs in [db.get(CourtSetting, cid)]}
    finally:
        db.close()


def test_initial_reconciliation_q01_15_q02_20_without_any_write(rig):
    code, logs, _ = rig.run()
    assert code == 0 and rig.sets() == []                                        # nenhuma escrita no motor
    assert not (rig.tooldir / "state.json").exists()
    d1, d2 = rig.view(1), rig.view(2)
    assert (d1["state"], d1["seconds"], d1["observedS"]) == ("observed", 15, 15)
    assert (d2["state"], d2["seconds"], d2["observedS"], d2["version"]) == ("observed", 20, 20, 0)
    assert d1["sync"] == "online" and d1["waitingForAgent"] is False


def test_order_for_one_court_only_applied_and_confirmed_by_reading_engine(rig):
    pd = settings(rig)
    rig.run()                                                                     # reconciliação
    assert rig.put(2, 30).json()["state"] == "pending"
    assert rig.view(2)["waitingForAgent"] is False                                # sincronizador está vivo
    code, logs, _ = rig.run()
    assert code == 0 and rig.sets() == [["--set", "02", "30"]]                    # só a Quadra 02
    d = rig.view(2)
    assert (d["state"], d["appliedS"], d["seconds"]) == ("applied", 30, 30)
    assert rig.view(1)["state"] == "observed" and rig.view(1)["seconds"] == 15
    assert json.loads((rig.tooldir / "state.json").read_text()) == {"01": 15, "02": 30}
    assert settings(rig) == pd                                                    # pre_s, post_s, row_version e servidor intactos


def test_duplicate_execution_is_idempotent_and_concurrent_run_is_blocked(rig):
    rig.put(2, 30)
    rig.run()
    rig.run()
    rig.run()
    assert rig.sets() == [["--set", "02", "30"]]
    assert rig.view(2)["version"] == 1 and rig.view(2)["state"] == "applied"
    # outra execução em curso (timer + manual): sai sem tocar em nada
    n = len(rig.argv())
    lock = (rig.state / ".duration-sync.run.lock").open("a+b")
    import fcntl
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        code, logs, _ = rig.run()
    finally:
        lock.close()
    assert code == 0 and logs[-1]["event"] == "ja_em_execucao" and len(rig.argv()) == n


def test_central_unavailable_leaves_engines_untouched_and_recovers(rig):
    rig.put(2, 10)
    rig.http.down = True
    code, logs, _ = rig.run()
    assert code == 0 and logs[-1]["event"] == "central_indisponivel"
    assert rig.argv() == []                                                       # nem leitura do motor
    assert rig.view(2)["state"] == "pending"
    rig.http.down = False
    code, _, _ = rig.run()
    assert code == 0 and rig.sets() == [["--set", "02", "10"]] and rig.view(2)["state"] == "applied"


def test_server_5xx_is_treated_as_unavailable(rig):
    class Boom:
        def request(self, *a, **k):
            import httpx
            return httpx.Response(503, text="indisponível")
    rig.put(2, 10)
    code, logs, _ = rig.run(http=Boom())
    assert code == 0 and logs[-1]["event"] == "central_indisponivel" and rig.argv() == []


def test_invalid_credential_exits_77_without_touching_engine_or_leaking_secret(rig):
    rig.creds.write_text(json.dumps({"token": "rag_token_invalido_000000000000", "signingKey": None}))
    os.chmod(rig.creds, 0o600)
    rig.put(2, 30)
    code, logs, raw = rig.run()
    assert code == 77 and logs[-1]["event"] == "credencial_recusada" and rig.argv() == []
    assert "rag_token_invalido" not in raw and rig.world.A.token not in raw
    assert rig.view(2)["state"] == "pending"


def test_stale_version_response_is_dropped_and_newest_order_wins(rig):
    class RacingTool(ReplayTempoTool):
        fired = False

        def set(self, number, seconds):
            super().set(number, seconds)
            if not RacingTool.fired:                                              # gestor muda de ideia durante a aplicação
                RacingTool.fired = True
                assert rig.put(2, 10).status_code == 200
    rig.put(2, 30)
    code, logs, _ = rig.run(tool=RacingTool(str(rig.script), sys.executable))
    assert code == 0 and any(l.get("rejected") == 409 for l in logs)             # v1 recusada pela central: não reenvia
    assert rig.view(2)["state"] == "pending" and rig.view(2)["version"] == 2 and rig.view(2)["appliedS"] is None
    code, _, _ = rig.run()
    assert rig.sets() == [["--set", "02", "30"], ["--set", "02", "10"]]
    assert rig.view(2)["state"] == "applied" and rig.view(2)["appliedS"] == 10


def test_tool_unavailable_is_reported_as_failure_not_applied(rig):
    rig.put(2, 30)
    rig.script.unlink()
    code, logs, _ = rig.run()
    assert code == 0
    d = rig.view(2)
    assert d["state"] == "failed" and d["appliedS"] is None and "indisponível" in d["error"]
    assert any(l.get("ok") is False and l["level"] == "warn" for l in logs)


def test_inactive_engine_is_not_confirmed_but_other_court_still_is(rig):
    (rig.tooldir / "mode.json").write_text(json.dumps({"inactive": ["02"]}))
    rig.put(1, 20)
    rig.put(2, 30)
    code, _, _ = rig.run()
    assert code == 0
    assert rig.view(1)["state"] == "applied" and rig.view(1)["appliedS"] == 20    # motores confirmados independentemente
    d2 = rig.view(2)
    assert d2["state"] == "failed" and "inativo" in d2["error"] and d2["appliedS"] is None


def test_restart_between_apply_and_confirmation_does_not_reapply(rig):
    class CutAfterSet(ReplayTempoTool):
        def set(self, number, seconds):
            super().set(number, seconds)
            rig.http.down = True                                                  # processo "morre"/rede cai antes de confirmar
    rig.put(2, 30)
    code, logs, _ = rig.run(tool=CutAfterSet(str(rig.script), sys.executable))
    assert code == 0 and rig.sets() == [["--set", "02", "30"]]
    assert rig.view(2)["state"] == "delivered" and rig.view(2)["appliedS"] is None
    rig.http.down = False
    code, _, _ = rig.run(http=FaultyHttp(rig.client))                             # novo "processo"
    assert rig.sets() == [["--set", "02", "30"]]                                  # --set não repete
    assert rig.view(2)["state"] == "applied" and rig.view(2)["appliedS"] == 30


def test_pinned_identity_blocks_other_server_or_arena(rig):
    rig.put(2, 30)
    for key, bad in (("serverId", "srv-de-outro-servidor-xx"), ("arenaId", "arena-de-outra-arena-xx")):
        good = rig.cfg[key]
        rig.cfg[key] = bad
        rig.write_cfg()
        code, logs, _ = rig.run()
        assert code == 65 and logs[-1]["event"] == "identidade_ou_dados_invalidos"
        assert rig.argv() == [] and not (rig.state / "duracao-replay.json").exists()
        rig.cfg[key] = good
        rig.write_cfg()
    assert rig.view(2)["state"] != "applied" and rig.view(2)["observedS"] is None  # nada foi lido nem gravado


def test_local_receipts_from_another_installation_are_refused(rig):
    rig.run()
    other = json.loads((rig.state / "duracao-replay.json").read_text())
    other["_identity"] = {"serverId": "outro-servidor-xxxx", "arenaId": rig.aid}
    (rig.state / "duracao-replay.json").write_text(json.dumps(other))
    code, logs, _ = rig.run()
    assert code == 65 and "outro servidor" in logs[-1]["error"]


def test_court_not_in_local_map_is_never_applied(rig):
    rig.cfg["courts"] = {"QUADRA_01": "01"}
    rig.write_cfg()
    rig.put(2, 30)
    code, logs, _ = rig.run()
    assert code == 0 and rig.sets() == []
    assert any("skipped" in l for l in logs) and rig.view(2)["state"] == "delivered"


def test_dry_run_is_read_only_everywhere(rig):
    rig.put(2, 30)
    code, logs, _ = rig.run("--dry-run")
    assert code == 0 and rig.sets() == []
    plan = [l for l in logs if l["event"] == "simulacao"]
    assert any(l.get("action") == "would_set" and l["courtKey"] == "QUADRA_02" and l["seconds"] == 30 for l in plan)
    assert any(l.get("engineRead") == {"QUADRA_01": 15, "QUADRA_02": 20} and l["writes"] == 0 for l in plan)
    assert not (rig.state / "duracao-replay.json").exists() and not (rig.tooldir / "state.json").exists()
    d = rig.view(2)
    assert d["state"] == "pending" and d["sync"] == "never" and d["waitingForAgent"] is True   # nem entrega nem prova de vida
    assert d["observedS"] is None


def test_sync_liveness_goes_offline_when_the_poller_stops(rig):
    rig.put(2, 30)
    rig.run()
    assert rig.view(2)["sync"] == "online"
    db = SessionLocal()
    db.get(LocalServer, rig.srv).duration_sync_at = utcnow().replace(year=2020)
    db.commit()
    db.close()
    rig.put(2, 20)
    d = rig.view(2)
    assert d["sync"] == "offline" and d["waitingForAgent"] is True and d["state"] == "pending"


def test_exclusive_entrypoint_does_not_load_agent_service_or_capture_code():
    root = Path(__file__).resolve().parents[1]
    code = ("import sys; sys.path.insert(0, %r); import replay_agent.duration_sync; "
            "bad = [m for m in sys.modules if m.startswith('replay_agent.') and m.split('.')[1] in "
            "('service','engine','render','renderjobs','relay','devices','recorder','capture','link','remote','assemble','clipper','ffplan')]; "
            "print(','.join(bad))" % str(root))
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == ""


@pytest.mark.parametrize("mutate,expected", [
    (lambda c: c["central"].update(base_url="http://central.exemplo"), "https"),
    (lambda c: c.update(stateDir="relativo"), "stateDir"),
    (lambda c: c["tool"].update(path="relativo.py"), "tool.path"),
    (lambda c: c.update(serverId="x"), "serverId"),
    (lambda c: c.update(courts={"QUADRA_01": "03"}), "courts"),
    (lambda c: c.update(courts={"QUADRA_01": "01", "QUADRA_09": "01"}), "courts"),
    (lambda c: c["tool"].update(sudo="sudo"), "tool.sudo"),
])
def test_invalid_config_exits_78(rig, mutate, expected):
    mutate(rig.cfg)
    rig.write_cfg()
    code, logs, _ = rig.run()
    assert code == 78 and expected in logs[-1]["error"] and rig.argv() == []


def test_open_permissions_on_state_dir_and_credentials_are_refused(rig):
    os.chmod(rig.creds, 0o644)
    code, logs, _ = rig.run()
    assert code == 78 and "0600" in logs[-1]["error"]
    os.chmod(rig.creds, 0o600)
    os.chmod(rig.state, 0o755)
    code, logs, _ = rig.run()
    assert code == 78 and "0700" in logs[-1]["error"]
    os.chmod(rig.state, 0o700)
    rig.creds.unlink()
    assert rig.run()[0] == 78


def test_tool_via_sudo_requires_root_owned_script(rig):
    from replay_agent.legacy_replay_duration import ToolError
    tool = ReplayTempoTool(str(rig.script), sys.executable, sudo="/usr/bin/sudo")
    if os.geteuid() == 0:
        tool._guard()                                   # arquivo do próprio root: aceito
    else:
        with pytest.raises(ToolError, match="root"):
            tool._guard()
    assert ReplayTempoTool(str(rig.script), sys.executable).prefix == () and tool.prefix == ("/usr/bin/sudo", "-n")


def test_logs_never_contain_credentials(rig):
    rig.put(2, 30)
    _, _, raw = rig.run()
    assert rig.world.A.token not in raw
    assert ds.clean("Authorization: Bearer abc.def-123 rag_abcdefghij rtsp://u:p@h/x", ["segredo123"]).count("abc.def") == 0
    assert "rag_abcdefghij" not in ds.clean("rag_abcdefghij") and "u:p@" not in ds.clean("rtsp://u:p@h/x")
    assert ds.clean("tem segredo123 aqui", ["segredo123"]) == "tem *** aqui"


# ====================================================================================================== Fase 4B: auxiliar privilegiado
import hashlib  # noqa: E402

import helper_env as he  # noqa: E402
from replay_agent.legacy_replay_duration import PrivilegedHelperTool  # noqa: E402


@pytest.fixture
def hrig(rig):
    if not he.IS_ROOT:
        pytest.skip("o auxiliar (via CLI) exige root para abdicar privilégios; testes unitários dele cobrem o restante")
    env = he.build_env()
    cli = he.cli_copy(env)
    rig.cfg["tool"] = {"kind": "helper", "path": str(cli), "python": sys.executable, "sudo": None}
    rig.write_cfg()
    rig.henv, rig.hcli = env, cli

    def hrun(*extra, tool=None, http=None):
        out = io.StringIO()
        code = ds.main(["--config", str(rig.cfg_path), *extra], http=http or rig.http, tool=tool, out=out)
        return code, [json.loads(l) for l in out.getvalue().splitlines()], out.getvalue()
    rig.hrun = hrun
    rig.hash = lambda: {n: hashlib.sha256(Path(env.files[n]).read_bytes()).hexdigest() for n in env.files}
    rig.jsons = lambda n: env.read(n)
    yield rig
    he.destroy(env)


def test_helper_reconciliation_reads_q01_15_q02_20_without_writing(hrig):
    before = hrig.hash()
    code, logs, _ = hrig.hrun()
    assert code == 0 and hrig.hash() == before
    d1, d2 = hrig.view(1), hrig.view(2)
    assert (d1["state"], d1["observedS"]) == ("observed", 15) and (d2["state"], d2["observedS"]) == ("observed", 20)


def test_helper_applies_one_court_atomically_and_confirms_by_reading_back(hrig):
    hrig.hrun()
    before = hrig.hash()
    pd = settings(hrig)
    assert hrig.put(2, 30).json()["state"] == "pending"
    code, logs, _ = hrig.hrun()
    assert code == 0
    assert hrig.jsons("02")["replay"]["duration_s"] == 30 and hrig.hash()["01"] == before["01"]   # só a Quadra 02
    d = hrig.view(2)
    assert (d["state"], d["appliedS"]) == ("applied", 30)
    assert settings(hrig) == pd
    again = hrig.henv.files["02"].stat()
    hrig.hrun()
    hrig.hrun()
    assert hrig.henv.files["02"].stat().st_mtime_ns == again.st_mtime_ns            # execução duplicada não reescreve


def test_helper_inactive_engine_and_invalid_policy_are_reported_as_failures(hrig):
    hrig.henv.set_engine("02", "inactive")
    hrig.put(2, 30)
    hrig.put(1, 20)
    hrig.hrun()
    assert hrig.view(1)["state"] == "applied" and hrig.view(2)["state"] == "failed" and "inativo" in hrig.view(2)["error"]
    hrig.henv.write_policy({**hrig.henv.policy, "owner": "root"})
    hrig.put(1, 10)
    hrig.hrun()
    d = hrig.view(1)
    assert d["state"] == "failed" and "código 65" in d["error"] and d["appliedS"] is None
    assert hrig.jsons("01")["duracao_segundos"] == 20


def test_helper_untrusted_installation_is_refused_before_execution(hrig):
    os.chmod(hrig.hcli, 0o775)
    hrig.put(2, 30)
    hrig.hrun()
    d = hrig.view(2)
    assert d["state"] == "failed" and "não é confiável" in d["error"] and hrig.jsons("02")["replay"]["duration_s"] == 20


def test_helper_data_file_symlink_attack_fails_safely(hrig):
    env = hrig.henv
    env.files["02"].unlink()
    env.files["02"].symlink_to(env.canary)
    hrig.put(2, 30)
    hrig.hrun()
    d = hrig.view(2)
    assert d["state"] == "failed" and d["appliedS"] is None and env.canary.read_text() == "NAO-ALTERAR\n"


def test_helper_restart_between_apply_and_confirmation(hrig):
    class Cut(PrivilegedHelperTool):
        def set(self, number, seconds):
            super().set(number, seconds)
            hrig.http.down = True
    hrig.put(2, 30)
    t = hrig.cfg["tool"]
    code, _, _ = hrig.hrun(tool=Cut(t["path"], t["python"], sudo=None))
    assert code == 0 and hrig.jsons("02")["replay"]["duration_s"] == 30 and hrig.view(2)["state"] == "delivered"
    stamp = hrig.henv.files["02"].stat().st_mtime_ns
    hrig.http.down = False
    code, _, _ = hrig.hrun(http=FaultyHttp(hrig.client))
    assert hrig.view(2)["state"] == "applied" and hrig.henv.files["02"].stat().st_mtime_ns == stamp   # sem 2ª gravação


def test_helper_central_down_and_bad_credential_never_reach_the_helper(hrig):
    hrig.put(2, 30)
    hrig.http.down = True
    code, logs, _ = hrig.hrun()
    assert code == 0 and logs[-1]["event"] == "central_indisponivel" and hrig.jsons("02")["replay"]["duration_s"] == 20
    hrig.http.down = False
    hrig.creds.write_text(json.dumps({"token": "rag_invalido_0000000000000000", "signingKey": None}))
    os.chmod(hrig.creds, 0o600)
    code, logs, _ = hrig.hrun()
    assert code == 77 and hrig.jsons("02")["replay"]["duration_s"] == 20


def test_helper_dry_run_writes_nothing(hrig):
    hrig.put(2, 30)
    before = hrig.hash()
    code, logs, _ = hrig.hrun("--dry-run")
    assert code == 0 and hrig.hash() == before
    assert any(l.get("action") == "would_set" for l in logs) and any(l.get("engineRead") == {"QUADRA_01": 15, "QUADRA_02": 20} for l in logs)


def test_helper_wrapper_rejects_arbitrary_arguments_without_running_anything(hrig):
    t = PrivilegedHelperTool(str(hrig.hcli), sys.executable, sudo=None)
    from replay_agent.legacy_replay_duration import ToolError
    for number, secs in (("03", 20), ("01", 25), ("01; reboot", 20), ("01", "20"), ("01", True)):
        with pytest.raises(ToolError):
            t.set(number, secs)
    with pytest.raises(ToolError):
        t.check("09")
    assert hrig.hash() == {n: hashlib.sha256(Path(hrig.henv.files[n]).read_bytes()).hexdigest() for n in hrig.henv.files}


def test_helper_output_parser_is_strict():
    from replay_agent.legacy_replay_duration import ToolError, helper_duration, parse_helper_output
    good = {"schema": 1, "manifest": "ok", "courts": {"01": {"duration": 15, "source": "ok", "engine": "active"}}}
    assert helper_duration(parse_helper_output(json.dumps(good)), "01") == 15
    for bad in ("", "x", "[]", json.dumps({**good, "schema": 2}), json.dumps({**good, "manifest": "x"}), json.dumps({"schema": 1})):
        with pytest.raises(ToolError):
            parse_helper_output(bad)
    for patch, msg in (({"source": "invalid"}, "íntegra"), ({"duration": 17}, "opções"), ({"duration": "15"}, "opções"),
                       ({"engine": "inactive"}, "inativo"), ({"engine": "unknown"}, "inativo")):
        data = json.loads(json.dumps(good))
        data["courts"]["01"].update(patch)
        with pytest.raises(ToolError, match=msg):
            helper_duration(data, "01")
    with pytest.raises(ToolError):
        helper_duration(good, "02")
