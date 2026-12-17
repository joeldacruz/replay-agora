"""Expediente semanal (`arena_open_hours`): migração idempotente e rotas do Portal/jogador agora cobertas por testes."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from sqlalchemy import create_engine, inspect, text

API_DIR = Path(__file__).resolve().parents[1]
P = "/api/platform"
DAY = {"enabled": True, "opens": "08:00", "closes": "22:00", "breaks": []}
WEEK = {d: dict(DAY) for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}


def alembic(url, *args):
    import os
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=API_DIR, env={**os.environ, "DATABASE_URL": url}, capture_output=True, text=True)


def test_migration_0018_creates_table_on_clean_install():
    url = f"sqlite:///{tempfile.mkdtemp()}/clean.db"
    assert alembic(url, "upgrade", "head").returncode == 0
    cols = {c["name"] for c in inspect(create_engine(url)).get_columns("arena_open_hours")}
    assert cols == {"arena_id", "schedule_json", "version", "search_step_minutes", "court_search_json", "updated_at"}


def test_migration_0018_preserves_a_table_created_by_hand_and_adds_missing_columns():
    url = f"sqlite:///{tempfile.mkdtemp()}/legacy.db"
    assert alembic(url, "upgrade", "0017").returncode == 0
    eng = create_engine(url)
    with eng.begin() as c:    # tabela "à mão" da produção, numa versão ANTIGA (sem court_search_json) e com dados
        c.execute(text("CREATE TABLE arena_open_hours (arena_id TEXT PRIMARY KEY, schedule_json TEXT NOT NULL, version INTEGER NOT NULL, "
                       "search_step_minutes INTEGER NOT NULL DEFAULT 60, updated_at TEXT)"))
        c.execute(text("INSERT INTO arena_open_hours VALUES (:a, :s, 7, 30, '2026-12-01T00:00:00+00:00')"), {"a": "a1", "s": '{"mon":1}'})
    assert alembic(url, "upgrade", "0018").returncode == 0
    with eng.begin() as c:
        row = c.execute(text("SELECT arena_id, schedule_json, version, search_step_minutes, court_search_json FROM arena_open_hours")).one()
    assert row == ("a1", '{"mon":1}', 7, 30, None)                                      # dados intactos; coluna nova nula
    assert "court_search_json" in {c["name"] for c in inspect(eng).get_columns("arena_open_hours")}
    assert alembic(url, "downgrade", "0017").returncode == 0                            # no-op: nunca apaga a tabela
    assert inspect(eng).has_table("arena_open_hours")
    with eng.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM arena_open_hours")).scalar() == 1
    assert alembic(url, "upgrade", "head").returncode == 0                              # reexecutável


def courts(client, h, arena):
    return [c["id"] for c in client.get(f"/api/arena/{arena}/courts", headers=h).json()]


def body(client, world, H, **kw):
    ids = courts(client, H("a_admin_arena"), world.A.id)
    return {"expectedVersion": 0, "searchStepMinutes": 60, "courtSearchSteps": {i: 60 for i in ids}, "days": WEEK, **kw}


def test_platform_hours_roundtrip_versioning_and_validation(client, world, H):
    root = H("root")
    url = f"{P}/arenas/{world.A.id}/open-hours"
    assert client.get(url, headers=root).json()["configured"] is False
    b = body(client, world, H)
    r = client.put(url, headers=root, json=b)
    assert r.status_code == 200 and r.json()["version"] == 1 and r.json()["configured"] is True
    assert client.put(url, headers=root, json=b).status_code == 409                        # versão antiga
    b["expectedVersion"] = 1
    b["days"] = {**WEEK, "mon": {"enabled": True, "opens": "08:00", "closes": "12:00", "breaks": [{"opens": "14:00", "closes": "22:00"}]}}
    assert client.put(url, headers=root, json=b).json()["version"] == 2
    bad = [dict(days={**WEEK, "mon": {**DAY, "opens": "25:00"}}), dict(days={k: v for k, v in WEEK.items() if k != "sun"}), dict(searchStepMinutes=7),
           dict(courtSearchSteps={}), dict(days={**WEEK, "tue": {"enabled": False, "opens": "08:00", "closes": "09:00", "breaks": [{"opens": "10:00", "closes": "11:00"}]}})]
    for kw in bad:
        assert client.put(url, headers=root, json={**b, "expectedVersion": 2, **kw}).status_code == 422, kw
    assert client.get(f"{P}/arenas/{world.B.id}/open-hours", headers=root).json()["configured"] is False      # isolamento por arena
    assert client.get(f"{P}/arenas/{'0' * 32}/open-hours", headers=root).status_code == 404


def test_hours_routes_require_the_right_credentials_and_membership(client, world, H):
    url = f"{P}/arenas/{world.A.id}/open-hours"
    assert client.get(url).status_code == 401
    for who in ("a_admin_arena", "a_user"):
        assert client.get(url, headers=H(who)).status_code in (401, 403)
    root = H("root")
    client.put(url, headers=root, json=body(client, world, H))
    ok = client.get(f"/api/arenas/{world.A.id}/open-hours", headers=H("a_user"))
    assert ok.status_code == 200 and ok.json()["configured"] is True
    assert client.get(f"/api/arenas/{world.B.id}/open-hours", headers=H("a_user")).status_code == 404       # não é membro da arena B
    assert client.get(f"/api/arenas/{world.A.id}/open-hours").status_code == 401
