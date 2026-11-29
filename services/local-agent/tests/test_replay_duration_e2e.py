"""Ponta a ponta simulada: Gestão (API real) -> central -> agente (módulo real) -> ferramenta instalada SIMULADA -> confirmação.

Nenhum serviço, Arduino, câmera, buffer ou acionamento real é usado; a ferramenta é um script de teste em diretório temporário."""
import os
import sys

import pytest

from app.db import SessionLocal
from app.models import ArenaAgent, Court, CourtSetting, LocalServer
from replay_agent import legacy_replay_duration as ld
from replay_agent.client import CentralRejected

BASE = "/api/agent/v1"

STUB = '''import sys, json, pathlib
st = pathlib.Path(__file__).with_name("state.json")
d = json.loads(st.read_text()) if st.exists() else {"01": 15, "02": 20}
if sys.argv[1] == "--set":
    d[sys.argv[2]] = int(sys.argv[3]); st.write_text(json.dumps(d))
elif sys.argv[1] == "--check":
    print("=== VERIFICACAO DURACAO DOS REPLAYS ===")
    print("FASE: active")
    for n in ("01", "02"):
        print("Q%s: fonte íntegra | duração %ds | replay active" % (n, d[n]))
    print("replayagora-botoeira01.service: active")
    print("replayagora-botoeira02.service: inactive")
'''


class Bridge:
    """Mesma interface de CentralClient.call(), mas direto no TestClient (sem rede real)."""
    def __init__(self, client, token, node):
        self.c, self.h = client, {"Authorization": f"Bearer {token}", "X-Agent-Node": node}
        self.down = False

    def call(self, method, path, json=None, timeout=30):
        if self.down:
            raise ConnectionError("central indisponível")
        r = self.c.request(method, BASE + path.replace("/remote", "/remote", 1), headers=self.h, json=json)
        if r.status_code >= 400:
            raise CentralRejected(r.status_code, r.text)
        return None if r.status_code == 204 or not r.content else r.json()


@pytest.fixture
def rig(client, world, H, tmp_path):
    node = "node-A-0001"
    assert client.post(f"{BASE}/register", headers={"Authorization": f"Bearer {world.A.token}", "X-Agent-Node": node},
                       json={"nodeId": node, "hostname": "replayagora-srv01", "courts": ["QUADRA_01", "QUADRA_02"]}).status_code == 200
    db = SessionLocal()
    ag = db.query(ArenaAgent).filter_by(arena_id=world.A.id).one()
    srv = LocalServer(arena_id=world.A.id, name="replayagora-srv01", agent_id=ag.id)
    db.add(srv)
    db.flush()
    ids = {}
    for c in db.query(Court).filter_by(arena_id=world.A.id).all():
        c.local_court_key = f"QUADRA_{c.number:02d}"                    # chaves reais confirmadas no banco da arena
        db.add(CourtSetting(court_id=c.id, arena_id=world.A.id, server_id=srv.id))
        ids[c.number] = c.id
    db.commit()
    srv_id = srv.id
    db.close()
    script = tmp_path / "replay_tempo_quadras.py"
    script.write_text(STUB)
    os.chmod(script, 0o755)
    state = tmp_path / "estado"
    state.mkdir(mode=0o700)

    class R:
        pass
    r = R()
    r.bridge, r.ids, r.srv, r.state = Bridge(client, world.A.token, node), ids, srv_id, state
    r.tool = ld.ReplayTempoTool(str(script), sys.executable)
    r.map = {"QUADRA_01": "01", "QUADRA_02": "02"}
    r.gestor, r.aid = H("a_admin_arena"), world.A.id
    r.client = client
    r.script = script
    r.sync = lambda: ld.sync_once(r.bridge, r.tool, state, expected_server_id=srv_id, expected_arena_id=world.A.id, court_numbers=r.map)
    return r


def view(r, n):
    return r.client.get(f"/api/arena/{r.aid}/courts/{r.ids[n]}/replay-duration", headers=r.gestor).json()


def test_portal_to_engine_flow_with_confirmation(rig):
    r = rig
    assert view(r, 2)["state"] == "unverified" and view(r, 2)["seconds"] is None
    out = r.client.put(f"/api/arena/{r.aid}/courts/{r.ids[2]}/replay-duration", headers=r.gestor, json={"seconds": 30}).json()
    assert out["state"] == "pending" and out["appliedS"] is None
    assert r.tool.check("02") == 20                                         # nada mudou no motor antes do agente agir
    rep = [x for x in r.sync() if "observed" not in x]
    assert rep == [{"courtKey": "QUADRA_02", "version": 1, "seconds": 30, "ok": True, "reported": True}]
    assert r.tool.check("02") == 30 and r.tool.check("01") == 15            # só a Quadra 02 mudou
    d = view(r, 2)
    assert (d["state"], d["appliedS"], d["seconds"]) == ("applied", 30, 30)
    assert view(r, 1)["state"] == "observed" and view(r, 1)["seconds"] == 15     # só leitura do motor
    assert r.sync() == []                                                     # nada novo


def test_offline_agent_then_recovery_and_lost_response(rig):
    r = rig
    r.client.put(f"/api/arena/{r.aid}/courts/{r.ids[1]}/replay-duration", headers=r.gestor, json={"seconds": 10})
    r.bridge.down = True
    with pytest.raises(ConnectionError):
        r.sync()
    assert view(r, 1)["state"] == "pending" and r.tool.check("01") == 15      # sem agente: nada aplicado nem declarado aplicado
    r.bridge.down = False
    assert [x for x in r.sync() if "observed" not in x][0]["reported"] is True
    d = view(r, 1)
    assert d["state"] == "applied" and r.tool.check("01") == 10
    # nova alteração e perda da resposta: o motor aplica, a confirmação cai, e depois se recupera sem repetir --set
    r.client.put(f"/api/arena/{r.aid}/courts/{r.ids[1]}/replay-duration", headers=r.gestor, json={"seconds": 30})
    real = r.bridge.call

    def flaky(method, path, json=None, timeout=30):
        if method == "POST":
            raise ConnectionError("queda ao confirmar")
        return real(method, path, json, timeout)
    r.bridge.call = flaky
    assert r.sync()[0]["reported"] is False
    assert r.tool.check("01") == 30 and view(r, 1)["state"] == "delivered" and view(r, 1)["appliedS"] is None
    r.bridge.call = real
    assert r.sync()[0]["reported"] is True
    assert view(r, 1)["state"] == "applied" and view(r, 1)["appliedS"] == 30


def test_tool_failure_shows_error_and_portal_retry_recovers(rig):
    r = rig
    r.client.put(f"/api/arena/{r.aid}/courts/{r.ids[2]}/replay-duration", headers=r.gestor, json={"seconds": 10})
    original = r.script.read_text()
    r.script.write_text("import sys; sys.exit(2)\n")
    os.chmod(r.script, 0o755)
    r.sync()
    d = view(r, 2)
    assert d["state"] == "failed" and d["appliedS"] is None and d["error"]
    r.script.write_text(original)
    os.chmod(r.script, 0o755)
    assert r.client.put(f"/api/arena/{r.aid}/courts/{r.ids[2]}/replay-duration", headers=r.gestor, json={"seconds": 10}).json()["version"] == 2
    r.sync()
    assert view(r, 2)["state"] == "applied" and r.tool.check("02") == 10
