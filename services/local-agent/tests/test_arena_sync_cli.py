"""CLI unificada arena_sync: configuração estrita, modo simulação sem escrita, isolamento entre quadras/passos, central fora do ar, logs sem segredos."""
import io
import json
import os
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay_agent import arena_sync as cli
from replay_agent.creds import CredentialStore

from test_sponsor_frame_sync import ARENA, entry, manifest, png  # noqa: E402

TOKEN = "rag_SECRETTOKEN123456"


@pytest.fixture
def box(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    creds = tmp_path / "creds.json"
    CredentialStore(creds).save(TOKEN, None)
    os.chmod(creds, 0o600)
    cfg = {"central": {"base_url": "https://central.example", "node_id": "node-arena-0001", "credentials_file": str(creds)},
           "arenaId": ARENA, "stateDir": str(state), "triggerConfig": str(tmp_path / "trigger-intervals.json")}
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps(cfg))
    return p, state, tmp_path


def fake_central(routes):
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path))
        assert TOKEN in req.headers["authorization"]
        for (m, suffix), fn in routes.items():
            if req.method == m and req.url.path.endswith(suffix):
                return fn(req)
        return httpx.Response(404, json={"detail": "nao"})
    return httpx.Client(base_url="https://central.example", transport=httpx.MockTransport(handler)), seen


def run(p, http, *a):
    out = io.StringIO()
    code = cli.main(["--config", str(p), *a], http=http, out=out)
    return code, [json.loads(l) for l in out.getvalue().splitlines()], out.getvalue()


def routes_ok():
    e, d = entry()
    m = manifest("QUADRA_01", [e], e["frameId"])
    return {("GET", "/remote/vibe-schedule/QUADRA_01"): lambda r: httpx.Response(200, json=m),
            ("GET", "/remote/vibe-schedule/QUADRA_02"): lambda r: httpx.Response(404, json={"detail": "sem agenda"}),
            ("GET", f"/remote/vibe-schedule/assets/{e['versionId']}"): lambda r: httpx.Response(200, content=d),
            ("POST", "/remote/vibe-schedule/QUADRA_01/receipt"): lambda r: httpx.Response(200, json={"ok": True}),
            ("GET", "/remote/trigger-interval"): lambda r: httpx.Response(200, json={"items": [{"courtKey": "QUADRA_01", "version": 1, "seconds": 5}]}),
            ("POST", "/remote/trigger-interval/QUADRA_01/result"): lambda r: httpx.Response(200, json={"ok": True}),
            ("POST", "/remote/trigger-interval/observed"): lambda r: httpx.Response(200, json={"ok": True})}, e


def test_full_cycle_one_court_failing_does_not_stop_the_other_or_the_other_step(box):
    p, state, tmp = box
    routes, e = routes_ok()
    http, seen = fake_central(routes)
    code, logs, raw = run(p, http)
    assert code == 0
    assert (state / "state" / "QUADRA_01.manifest.json").exists() and not (state / "state" / "QUADRA_02.manifest.json").exists()
    assert any(l["event"] == "frames_central_recusou" and l["court"] == "QUADRA_02" for l in logs)
    assert json.loads((tmp / "trigger-intervals.json").read_text())["intervals"] == {"QUADRA_01": 5}
    assert TOKEN not in raw and "SECRETTOKEN" not in raw


def test_dry_run_writes_nothing_and_posts_nothing(box):
    p, state, tmp = box
    routes, e = routes_ok()
    http, seen = fake_central(routes)
    code, logs, _ = run(p, http, "--dry-run")
    assert code == 0 and not list((state / "frames").glob("*"))
    assert not (tmp / "trigger-intervals.json").exists() and not any(m == "POST" for m, _ in seen)
    assert not (state / "state" / "QUADRA_01.manifest.json").exists()
    assert any(l["event"] == "simulacao_frames" for l in logs) and any(l["event"] == "simulacao_intervalo" for l in logs)


def test_central_down_exits_zero_and_keeps_cached_state(box):
    p, state, tmp = box
    routes, e = routes_ok()
    http, _ = fake_central(routes)
    run(p, http)
    before = (state / "state" / "QUADRA_01.manifest.json").read_bytes()
    down = httpx.Client(base_url="https://central.example", transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x"))))
    code, logs, _ = run(p, down)
    assert code == 0 and (state / "state" / "QUADRA_01.manifest.json").read_bytes() == before
    assert any(l["event"] == "central_indisponivel" for l in logs)


def test_credential_rejected_exit_77(box):
    p, state, tmp = box
    http = httpx.Client(base_url="https://central.example", transport=httpx.MockTransport(lambda r: httpx.Response(401, json={"detail": "token"})))
    code, logs, _ = run(p, http)
    assert code == 77


def test_only_selects_a_single_step(box):
    p, state, tmp = box
    routes, e = routes_ok()
    http, seen = fake_central(routes)
    run(p, http, "--only", "trigger-interval")
    assert all("vibe-schedule" not in path for _, path in seen) and (tmp / "trigger-intervals.json").exists()


@pytest.mark.parametrize("mut", [lambda c: c["central"].update(base_url="http://evil.example"), lambda c: c.update(arenaId="x"),
                                 lambda c: c.update(stateDir="relativo"), lambda c: c.update(courts=["QUADRA_03"]), lambda c: c["central"].update(node_id="")])
def test_invalid_config_exit_78(box, mut):
    p, state, tmp = box
    c = json.loads(p.read_text())
    mut(c)
    p.write_text(json.dumps(c))
    code, logs, _ = run(p, httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))))
    assert code == 78


def test_open_state_dir_or_credentials_are_refused(box):
    p, state, tmp = box
    os.chmod(state, 0o755)
    assert run(p, None)[0] == 78
    os.chmod(state, 0o700)
    os.chmod(tmp / "creds.json", 0o644)
    assert run(p, None)[0] == 78


def test_second_concurrent_run_exits_without_doing_anything(box):
    import fcntl
    p, state, tmp = box
    held = (state / ".arena-sync.run.lock").open("a+b")
    fcntl.flock(held, fcntl.LOCK_EX)
    http, seen = fake_central(routes_ok()[0])
    code, logs, _ = run(p, http)
    held.close()
    assert code == 0 and seen == [] and logs[-1]["event"] == "ja_em_execucao"
