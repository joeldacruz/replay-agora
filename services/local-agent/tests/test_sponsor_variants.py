"""Escolha local de variantes de publicidade: expiração sem a central, base intocada, entradas inválidas."""
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay_agent import sponsor_variants as sv

BASE = {"versionId": "base00000001", "sha256": "a" * 64, "bytes": 1000}
VAR = lambda a, b, i="var000000001": {"from": a, "to": b, "versionId": i, "sha256": "b" * 64, "bytes": 2000}
ENTRY = lambda **k: {**BASE, "ads": {"state": "ok", "validUntil": "2026-12-30", "variants": [VAR("2026-12-20", "2026-12-25")], **k}}


def test_variant_is_used_only_inside_its_dates_and_base_is_unchanged():
    e = ENTRY()
    assert sv.pick(e, date(2026, 12, 22))["source"] == "ads" and sv.pick(e, date(2026, 12, 22))["versionId"] == "var000000001"
    for d in (date(2026, 12, 19), date(2026, 12, 26)):
        p = sv.pick(e, d)
        assert p["source"] == "base" and p["versionId"] == BASE["versionId"] and p["sha256"] == BASE["sha256"]
    assert sv.pick(e, date(2026, 12, 20))["source"] == "ads" and sv.pick(e, date(2026, 12, 25))["source"] == "ads"      # limites inclusivos


def test_expires_after_valid_until_without_a_new_manifest():
    e = ENTRY(variants=[VAR("2026-12-20", "2027-02-01")])
    assert sv.pick(e, date(2026, 12, 30))["source"] == "ads"
    p = sv.pick(e, date(2026, 12, 31))                                        # central sumiu: passou do prazo do manifesto
    assert p["source"] == "base" and "expirado" in p["reason"]


@pytest.mark.parametrize("ads", [None, {}, {"state": "incompatible", "validUntil": "2026-12-30", "variants": [VAR("2026-12-20", "2026-12-25")]},
                                 {"state": "ok", "validUntil": "ontem", "variants": [VAR("2026-12-20", "2026-12-25")]},
                                 {"state": "ok", "validUntil": "2026-12-30", "variants": "x"}])
def test_missing_or_unusable_ads_fall_back_to_base(ads):
    e = {**BASE} if ads is None else {**BASE, "ads": ads}
    assert sv.pick(e, date(2026, 12, 22))["source"] == "base"


@pytest.mark.parametrize("bad", [{**VAR("2026-12-20", "2026-12-25"), "sha256": "xyz"}, {**VAR("2026-12-20", "2026-12-25"), "versionId": "../x"},
                                 {**VAR("2026-12-20", "2026-12-25"), "bytes": 0}, {**VAR("2026-12-20", "2026-12-25"), "bytes": "9"},
                                 VAR("2026-12-25", "2026-12-20"), VAR("2026-13-01", "2026-13-02"), VAR("20-12-2026", "25-12-2026"), "texto", None])
def test_invalid_variant_fields_never_apply(bad):
    assert sv.pick(ENTRY(variants=[bad]), date(2026, 12, 22))["source"] == "base"


def test_local_day_uses_sao_paulo_and_receipt_reports_what_was_applied():
    assert sv.local_today(datetime(2026, 12, 25, 2, 30, tzinfo=ZoneInfo("UTC"))) == date(2026, 12, 24)      # 23:30 em São Paulo
    with pytest.raises(ValueError):
        sv.local_today(datetime(2026, 12, 25, 2, 30))
    picked = sv.pick(ENTRY(), date(2026, 12, 22))
    body = sv.receipt({"revision": "c" * 64}, picked)
    assert body == {"revision": "c" * 64, "versionId": "var000000001", "sha256": "b" * 64, "ok": True}
    assert sv.receipt({"revision": "c" * 64}, picked, ok=False, error="x" * 900)["error"] == "x" * 300
