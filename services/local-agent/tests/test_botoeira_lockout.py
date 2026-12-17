"""Bloqueio da botoeira: relógio monotônico, independência por quadra, 0 desativa, descartes não reiniciam a contagem, hot-reload seguro,
aplicador atômico com leitura de volta e ciclo com a central (cliente fake)."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay_agent import botoeira_lockout as bl, trigger_interval_sync as tis


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_default_5s_blocks_repeat_and_does_not_restart_on_discarded_presses():
    clk = Clock()
    lk = bl.Lockout(clock=clk)
    assert lk.allow("QUADRA_01")
    results = []
    for dt in (1, 1, 1, 1):                                     # t=1,2,3,4: descartados
        clk.t += dt
        results.append(lk.allow("QUADRA_01"))
    assert results == [False] * 4
    clk.t += 1.01                                               # t=5.01 desde o aceito (e não desde o último descarte)
    assert lk.allow("QUADRA_01")
    assert lk.discarded["QUADRA_01"] == 4 and lk.accepted["QUADRA_01"] == 2


def test_boundary_exactly_interval_is_allowed():
    clk = Clock()
    lk = bl.Lockout(clock=clk)
    assert lk.allow("QUADRA_01")
    clk.t += 4.999
    assert not lk.allow("QUADRA_01")
    clk.t += 0.001
    assert lk.allow("QUADRA_01")


def test_courts_are_independent():
    clk = Clock()
    lk = bl.Lockout(clock=clk)
    assert lk.allow("QUADRA_01") and lk.allow("QUADRA_02")
    clk.t += 2
    assert not lk.allow("QUADRA_01") and not lk.allow("QUADRA_02")
    clk.t += 3.1
    assert lk.allow("QUADRA_02") and lk.allow("QUADRA_01")


def test_zero_disables_and_unknown_court_is_never_blocked(tmp_path):
    cfg = tmp_path / "t.json"
    cfg.write_text(json.dumps({"schema": 1, "intervals": {"QUADRA_01": 0}}))
    clk = Clock()
    lk = bl.Lockout(cfg, clock=clk)
    assert all(lk.allow("QUADRA_01") for _ in range(5))
    assert lk.allow("QUADRA_02") and not lk.allow("QUADRA_02")      # Q02 segue no padrão 5 s
    assert lk.allow("OUTRA") and lk.allow("OUTRA")


def test_uses_monotonic_clock_by_default_not_wall_clock(monkeypatch):
    import time
    lk = bl.Lockout()
    assert lk._clock is time.monotonic
    monkeypatch.setattr(time, "time", lambda: 0.0)               # relógio de parede irrelevante
    assert lk.allow("QUADRA_01") and not lk.allow("QUADRA_01")


def test_hot_reload_changes_interval_without_restart_and_keeps_last_valid_on_error(tmp_path):
    cfg = tmp_path / "t.json"
    cfg.write_text(json.dumps({"schema": 1, "intervals": {"QUADRA_01": 10}}))
    clk = Clock()
    lk = bl.Lockout(cfg, clock=clk)
    assert lk.allow("QUADRA_01") and lk.interval("QUADRA_01") == 10
    clk.t += 6
    assert not lk.allow("QUADRA_01")
    cfg.write_text(json.dumps({"schema": 1, "intervals": {"QUADRA_01": 3}}))
    os.utime(cfg, ns=(2_000_000_000, 2_000_000_000))
    clk.t += 1.5                                                # passou o ciclo de recarga
    assert lk.allow("QUADRA_01") and lk.interval("QUADRA_01") == 3
    for bad in ("{lixo", json.dumps({"schema": 1, "intervals": {"QUADRA_01": 99}}), json.dumps({"schema": 2}), json.dumps({"schema": 1, "intervals": {"QUADRA_01": "7"}})):
        cfg.write_text(bad)
        os.utime(cfg, ns=(3_000_000_000 + len(bad), 3_000_000_000 + len(bad)))
        clk.t += 1.5
        lk.allow("QUADRA_01")
        assert lk.interval("QUADRA_01") == 3, bad                # inválido nunca zera nem altera
    cfg.unlink()
    clk.t += 1.5
    lk.allow("QUADRA_01")
    assert lk.interval("QUADRA_01") == 3


def test_partial_invalid_entries_only_ignore_the_bad_court():
    assert bl.parse_config({"schema": 1, "intervals": {"QUADRA_01": 8, "QUADRA_02": -1, "X": 3}}) == {"QUADRA_01": 8}
    assert bl.parse_config({"schema": 1, "intervals": {"QUADRA_01": True}}) == {}
    assert bl.parse_config({"schema": 1, "intervals": {"QUADRA_01": 5.0}}) == {}


def test_symlink_config_is_ignored(tmp_path):
    real = tmp_path / "real.json"
    real.write_text(json.dumps({"schema": 1, "intervals": {"QUADRA_01": 0}}))
    link = tmp_path / "link.json"
    link.symlink_to(real)
    lk = bl.Lockout(link, clock=Clock())
    assert lk.allow("QUADRA_01") and not lk.allow("QUADRA_01")


# ------------------------------------------------------------------------------------------------ aplicador
def test_apply_value_is_atomic_preserves_other_court_and_reads_back(tmp_path):
    cfg = tmp_path / "trigger-intervals.json"
    assert tis.apply_value(cfg, "QUADRA_01", 5) == 5
    assert tis.apply_value(cfg, "QUADRA_02", 0) == 0
    assert tis.apply_value(cfg, "QUADRA_01", 12) == 12
    assert tis.current(cfg) == {"QUADRA_01": 12, "QUADRA_02": 0}
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".tmp-")]


@pytest.mark.parametrize("court,sec", [("QUADRA_03", 5), ("QUADRA_01", 31), ("QUADRA_01", -1), ("QUADRA_01", 1.5), ("QUADRA_01", True)])
def test_apply_rejects_invalid_and_leaves_file_untouched(tmp_path, court, sec):
    cfg = tmp_path / "t.json"
    tis.apply_value(cfg, "QUADRA_01", 7)
    before = cfg.read_bytes()
    with pytest.raises(tis.ApplyError):
        tis.apply_value(cfg, court, sec)
    assert cfg.read_bytes() == before


def test_apply_refuses_symlink_and_missing_dir(tmp_path):
    real = tmp_path / "real.json"
    real.write_text("{}")
    link = tmp_path / "l.json"
    link.symlink_to(real)
    with pytest.raises(tis.ApplyError):
        tis.apply_value(link, "QUADRA_01", 5)
    with pytest.raises(tis.ApplyError):
        tis.apply_value(tmp_path / "nao" / "t.json", "QUADRA_01", 5)


class FakeCentral:
    def __init__(self, items):
        self.items, self.posts = items, []

    def call(self, method, path, json=None, **kw):
        if method == "GET":
            return {"items": self.items}
        self.posts.append((path, json))
        return {"ok": True}


def test_sync_once_applies_reports_read_back_and_observed(tmp_path):
    cfg = tmp_path / "t.json"
    c = FakeCentral([{"courtKey": "QUADRA_01", "version": 3, "seconds": 8}, {"courtKey": "QUADRA_02", "version": 1, "seconds": 0}])
    rep = tis.sync_once(c, cfg)
    assert [a["seconds"] for a in rep["applied"]] == [8, 0] and rep["observed"] == 2
    res = [b for p, b in c.posts if p.endswith("/result")]
    assert res[0] == {"version": 3, "requestedS": 8, "ok": True, "observedS": 8}
    assert c.posts[-1][0] == "/remote/trigger-interval/observed"
    assert tis.current(cfg) == {"QUADRA_01": 8, "QUADRA_02": 0}


def test_sync_once_dry_run_changes_nothing_and_reports_nothing(tmp_path):
    cfg = tmp_path / "t.json"
    c = FakeCentral([{"courtKey": "QUADRA_01", "version": 1, "seconds": 8}])
    rep = tis.sync_once(c, cfg, dry_run=True)
    assert rep["applied"][0]["wouldApply"] and not cfg.exists() and c.posts == []


def test_sync_once_failure_reports_ok_false_without_secrets_and_ignores_invalid_orders(tmp_path):
    cfg = tmp_path / "t.json"
    cfg.write_text("{}")
    cfg.chmod(0o444)
    c = FakeCentral([{"courtKey": "QUADRA_01", "version": 1, "seconds": 40}, {"courtKey": "QUADRA_09", "version": 1, "seconds": 3}])
    rep = tis.sync_once(c, cfg)
    assert len(rep["failed"]) == 2 and rep["applied"] == [] and c.posts == []
    cfg.unlink()
    (tmp_path / "ro").mkdir(mode=0o500)
    c2 = FakeCentral([{"courtKey": "QUADRA_01", "version": 2, "seconds": 5}])
    if os.geteuid() != 0:
        rep = tis.sync_once(c2, tmp_path / "ro" / "t.json")
        assert c2.posts[0][1]["ok"] is False
