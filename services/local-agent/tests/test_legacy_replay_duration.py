"""Agente: aplicação da duração por quadra via ferramenta instalada (simulada), sem rede, serviços ou hardware reais."""
import json
import os
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay_agent import legacy_replay_duration as ld
from replay_agent.client import CentralRejected

SRV, ARENA = "srv-1", "arena-1"


class FakeTool:
    def __init__(self, values=None, fail_set=False, drift=False):
        self.values = values or {"01": 15, "02": 20}
        self.fail_set, self.drift, self.calls = fail_set, drift, []

    def check(self, n):
        self.calls.append(("check", n))
        return self.values[n]

    def set(self, n, s):
        self.calls.append(("set", n, s))
        if self.fail_set:
            raise ld.ToolError("ferramenta recusou a operação (código 2)")
        if not self.drift:
            self.values[n] = s


class FakeClient:
    def __init__(self, items, server=SRV, arena=ARENA):
        self.items, self.server, self.arena = items, server, arena
        self.posts, self.fail_post, self.reject = [], False, None

    def call(self, method, path, json=None, timeout=30):
        if method == "GET":
            assert path == "/remote/replay-duration"
            return {"serverId": self.server, "arenaId": self.arena, "items": self.items}
        assert method == "POST"
        if self.reject:
            raise CentralRejected(self.reject, "recusado")
        if self.fail_post:
            raise ConnectionError("central fora do ar")
        self.posts.append((path, json))
        return {"ok": True}


@pytest.fixture
def state(tmp_path):
    d = tmp_path / "estado"
    d.mkdir(mode=0o700)
    return d


def run(client, tool, state):
    return ld.sync_once(client, tool, state, expected_server_id=SRV, expected_arena_id=ARENA)


def item(key="QUADRA_02", version=1, seconds=30):
    return {"courtKey": key, "version": version, "seconds": seconds}


def test_applies_only_the_requested_court_and_reports_observed_value(state):
    tool, client = FakeTool(), FakeClient([item("QUADRA_02", 1, 30)])
    rep = run(client, tool, state)
    assert tool.values == {"01": 15, "02": 30}                                       # Q01 intacta
    assert [c for c in tool.calls if c[0] == "set"] == [("set", "02", 30)]
    assert client.posts == [("/remote/replay-duration/QUADRA_02/result",
                             {"version": 1, "requestedS": 30, "ok": True, "observedS": 30, "error": None})]
    assert rep[0]["reported"] is True
    assert stat.S_IMODE((state / "duracao-replay.json").stat().st_mode) == 0o600


def test_invalid_items_are_ignored_without_touching_the_tool(state):
    bad = [item("QUADRA_09", 1, 20), item("QUADRA_01", 1, 12), item("QUADRA_01", 1, "20"), item("QUADRA_01", 0, 20),
           {"courtKey": "QUADRA_01", "version": 1, "seconds": 20, "cmd": "rm -rf /"}, item("../../etc", 1, 20), "x", 7]
    tool, client = FakeTool(), FakeClient(bad)
    rep = run(client, tool, state)
    assert tool.calls == [] and client.posts == []
    assert len(rep) == len(bad) and all("skipped" in r for r in rep)


def test_identity_mismatch_is_refused_before_any_action(state):
    for client in (FakeClient([item()], server="outro"), FakeClient([item()], arena="outra")):
        tool = FakeTool()
        with pytest.raises(ValueError, match="outro servidor"):
            run(client, tool, state)
        assert tool.calls == [] and client.posts == []


def test_tool_failure_is_reported_and_not_claimed_applied(state):
    tool, client = FakeTool(fail_set=True), FakeClient([item("QUADRA_02", 1, 30)])
    run(client, tool, state)
    path, body = client.posts[0]
    assert body["ok"] is False and body["observedS"] is None
    assert "recusou" in body["error"] and tool.values["02"] == 20


def test_readback_mismatch_is_failure(state):
    tool, client = FakeTool(drift=True), FakeClient([item("QUADRA_02", 1, 30)])
    run(client, tool, state)
    assert client.posts[0][1]["ok"] is False and client.posts[0][1]["error"] == "valor lido do motor difere do pedido"


def test_replay_of_same_message_is_idempotent(state):
    tool, client = FakeTool(), FakeClient([item("QUADRA_02", 1, 30)])
    run(client, tool, state)
    sets = len([c for c in tool.calls if c[0] == "set"])
    run(client, tool, state)                                                         # central reoferece (resposta perdida)
    assert len([c for c in tool.calls if c[0] == "set"]) == sets == 1                # --set não é repetido
    assert len(client.posts) == 2 and client.posts[0] == client.posts[1]             # mas a confirmação é reenviada


def test_unreported_result_survives_central_outage_and_is_retried(state):
    tool, client = FakeTool(), FakeClient([item("QUADRA_02", 1, 20)])
    client.fail_post = True
    rep = run(client, tool, state)
    assert rep[0]["reported"] is False and client.posts == []
    assert json.loads((state / "duracao-replay.json").read_text())["QUADRA_02"]["unreported"] is True
    client.fail_post, client.items = False, []                                        # central voltou (e já nada a oferecer)
    run(client, tool, state)
    assert len(client.posts) == 1 and client.posts[0][1]["observedS"] == 20
    assert json.loads((state / "duracao-replay.json").read_text())["QUADRA_02"]["unreported"] is False
    assert [c for c in tool.calls if c[0] == "set"] == []                              # já estava em 20: não reescreve


def test_stale_version_rejection_stops_retrying_and_older_version_is_not_applied(state):
    tool, client = FakeTool(), FakeClient([item("QUADRA_02", 3, 10)])
    client.reject = 409
    rep = run(client, tool, state)
    assert rep[0]["rejected"] == 409
    client.reject, client.items = None, [item("QUADRA_02", 2, 30)]                    # ordem antiga reaparece
    rep = run(client, tool, state)
    assert rep == [{"courtKey": "QUADRA_02", "skipped": "versão anterior à já tratada"}]
    assert tool.values["02"] == 10 and client.posts == []


def test_state_dir_must_be_private_and_not_a_symlink(tmp_path):
    open_dir = tmp_path / "aberta"
    open_dir.mkdir(mode=0o755)
    with pytest.raises(ValueError, match="privada"):
        run(FakeClient([]), FakeTool(), open_dir)
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(ValueError, match="simbólico"):
        run(FakeClient([]), FakeTool(), link)


# ---------------------------------------------------------------- invólucro da ferramenta (script simulado)
def make_script(tmp_path, body, mode=0o755):
    p = tmp_path / "replay_tempo_quadras.py"
    p.write_text(body)
    os.chmod(p, mode)
    return p


STUB = '''import sys, json, pathlib
log = pathlib.Path(__file__).with_name("argv.log")
log.open("a").write(json.dumps(sys.argv[1:]) + "\\n")
st = pathlib.Path(__file__).with_name("state.json")
d = json.loads(st.read_text()) if st.exists() else {"01": 15, "02": 20}
if sys.argv[1] == "--set":
    d[sys.argv[2]] = int(sys.argv[3]); st.write_text(json.dumps(d))
elif sys.argv[1] == "--check":
    print("Quadra 01: %d segundos" % d["01"]); print("Quadra 02: %d segundos" % d["02"])
'''


def test_tool_wrapper_uses_fixed_argv_without_shell(tmp_path):
    script = make_script(tmp_path, STUB)
    tool = ld.ReplayTempoTool(str(script), sys.executable)
    assert tool.check("02") == 20
    tool.set("02", 30)
    assert tool.check("02") == 30 and tool.check("01") == 15
    argv = [json.loads(x) for x in (tmp_path / "argv.log").read_text().splitlines()]
    assert ["--set", "02", "30"] in argv and all(a[0] in ("--set", "--check") for a in argv)
    for number, secs in (("03", 20), ("02", 12), ("02; reboot", 20), ("02", "20"), ("02", True)):
        with pytest.raises(ld.ToolError):
            tool.set(number, secs)
    assert not any("reboot" in l for l in (tmp_path / "argv.log").read_text().splitlines())


def test_tool_wrapper_refuses_unsafe_script_and_bad_output(tmp_path):
    with pytest.raises(ld.ToolError, match="indisponível"):
        ld.ReplayTempoTool(str(tmp_path / "nao-existe.py"), sys.executable).check("01")
    script = make_script(tmp_path, STUB, 0o777)
    with pytest.raises(ld.ToolError, match="escrita aberta"):
        ld.ReplayTempoTool(str(script), sys.executable).check("01")
    os.chmod(script, 0o755)
    script.write_text("print('formato desconhecido')\n")
    with pytest.raises(ld.ToolError, match="não reconhecida"):
        ld.ReplayTempoTool(str(script), sys.executable).check("01")
    script.write_text("import sys; sys.exit(3)\n")
    with pytest.raises(ld.ToolError, match="código 3"):
        ld.ReplayTempoTool(str(script), sys.executable).check("01")


@pytest.mark.parametrize("out,number,expected", [
    ("Quadra 01: 15 segundos\nQuadra 02: 20 segundos\n", "02", 20),
    ('{"01": 15, "02": 30}', "02", 30),
    ('{"02": {"seconds": 10}}', "02", 10),
])
def test_parse_check_accepts_known_shapes(out, number, expected):
    assert ld.parse_check(out, number) == expected


@pytest.mark.parametrize("out", ["", "Quadra 01: 15 segundos", "Quadra 02: 17 segundos", "Quadra 02: 20 segundos\nQuadra 02: 30 segundos", "{}"])
def test_parse_check_rejects_ambiguity(out):
    with pytest.raises(ld.ToolError):
        ld.parse_check(out, "02")
