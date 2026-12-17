"""SQL injection / entrada hostil nas rotas NOVAS de patrocinadores e personalização: nunca 5xx, nunca vazamento de erro de banco,
nunca dados de outra arena, banco intacto. (A guarda estática contra SQL textual está em test_sql_injection.py.)"""
from urllib.parse import quote

import pytest
from sqlalchemy import func

from ad_helpers import P, day, mk_campaign, mk_frame, mk_sponsor, put_slots, setup_ready, upload
from app.db import SessionLocal
from app.models import AdCampaign, AdSponsor, User

PAYLOADS = ["' OR '1'='1", "' OR 1=1 --", "'; DROP TABLE ad_campaigns;--", "x' UNION SELECT password_hash FROM users--", '" OR ""="',
            "%' OR '%'='", "\x00' OR '1'='1", "1; SELECT pg_sleep(5)--", "{{7*7}}", "${jndi:ldap://x}", "../../etc/passwd", "<script>alert(1)</script>", "a" * 3000]
LEAK = ("sqlite", "syntax error", "operationalerror", "programmingerror", "sqlalchemy", "traceback", "no such table", "password_hash", "unrecognized token")


def _strip_echo(node):
    """O FastAPI devolve em 422 o valor recebido (`input`) e o padrão exigido (`ctx`): é eco do que o cliente enviou, não vazamento."""
    if isinstance(node, dict):
        return {k: _strip_echo(v) for k, v in node.items() if k not in ("input", "ctx", "msg")}
    if isinstance(node, list):
        return [_strip_echo(v) for v in node]
    return node


CUR = {"payload": ""}


def clean(r):
    assert r.status_code < 500, (r.status_code, r.text[:200])
    assert r.headers["content-type"].split(";")[0] in ("application/json", "image/png", "image/jpeg", "image/webp", "video/mp4"), r.headers["content-type"]
    low = r.text.lower()
    if r.status_code == 422 and r.headers["content-type"].startswith("application/json"):
        import json
        low = json.dumps(_strip_echo(r.json())).lower()
    import json as _j
    p = CUR["payload"]
    if p:                                                           # o texto hostil aceito volta como TEXTO literal (eco do próprio envio)
        for form in (p, _j.dumps(p)[1:-1], _j.dumps(p, ensure_ascii=False)[1:-1]):
            low = low.replace(form.lower(), "")
    assert not any(w in low for w in LEAK), r.text[:300]


@pytest.mark.parametrize("payload", PAYLOADS)
def test_path_and_query_parameters_with_hostile_values(client, world, H, payload):
    CUR["payload"] = payload
    root = H("root")
    s, a, f = setup_ready(client, root, world.A.id)
    seg = quote(payload, safe="")
    for path in (f"/arenas/{seg}/sponsors", f"/sponsors/{seg}", f"/sponsor-assets/{seg}/image", f"/arenas/{seg}/sponsor-campaigns",
                 f"/sponsor-campaigns/{seg}", f"/frames/{seg}/ad-slots", f"/arenas/{seg}/ad-slot-templates", f"/arenas/{seg}/personalization/overview",
                 f"/arenas/{seg}/personalization/frames", f"/arenas/{seg}/personalization/sync", f"/frames/{seg}/history",
                 f"/arenas/{world.A.id}/personalization/test-renders/{seg}"):
        clean(client.get(P + path, headers=root))
    for params in ({"phase": payload}, {"slot": payload}, {"courtId": payload}):
        r = client.get(f"{P}/arenas/{world.A.id}/sponsor-campaigns", headers=root, params=params)
        clean(r)
        assert r.status_code in (200, 422)
        if r.status_code == 200:
            assert r.json() == []                                           # filtro hostil não devolve (nem amplia) resultados
    clean(client.get(f"{P}/arenas/{world.A.id}/personalization/overview", headers=root, params={"courtIds": payload}))
    clean(client.get(f"{P}/sponsor-assets/{a['id']}/image", headers=root, params={"kind": payload}))
    clean(client.get(f"{P}/arenas/{world.A.id}/personalization/frames", headers=root, params={"archived": payload}))


@pytest.mark.parametrize("payload", PAYLOADS)
def test_bodies_with_hostile_values_are_rejected_or_stored_as_literal_text(client, world, H, payload):
    CUR["payload"] = payload
    root = H("root")
    A = world.A.id
    s, a, f = setup_ready(client, root, A)
    court = client.get(f"/api/arena/{A}/courts", headers=H("a_admin_arena")).json()[0]["id"]
    users_before = SessionLocal().query(func.count(User.id)).scalar()
    for r in (client.post(f"{P}/arenas/{A}/sponsors", headers=root, json={"name": payload, "notes": payload}),
              client.patch(f"{P}/sponsors/{s['id']}", headers=root, json={"name": payload}),
              client.post(f"{P}/arenas/{A}/sponsor-campaigns", headers=root, json={"sponsorId": payload, "slot": 1, "start": day(0), "end": day(3)}),
              client.post(f"{P}/arenas/{A}/sponsor-campaigns", headers=root, json={"sponsorId": s["id"], "slot": 1, "courtIds": [payload], "start": day(0), "end": day(3)}),
              client.post(f"{P}/arenas/{A}/sponsor-campaigns", headers=root, json={"sponsorId": s["id"], "slot": 1, "courtIds": [court], "start": payload, "end": day(3)}),
              client.post(f"{P}/arenas/{A}/sponsor-campaigns", headers=root, json={"sponsorId": s["id"], "slot": 1, "courtIds": [court], "start": day(0), "end": day(3), "notes": payload}),
              client.post(f"{P}/arenas/{A}/sponsor-campaigns", headers=root, json={"sponsorId": s["id"], "slot": 1, "courtIds": [court], "start": day(0), "end": day(3),
                                                                                    "placement": {"background": payload}}),
              client.put(f"{P}/frames/{f['id']}/ad-slots", headers=root, json={"expectedRevision": payload[:60], "slots": []}),
              client.put(f"{P}/frames/{f['id']}/ad-slots", headers=root, json={"expectedRevision": "x", "slots": [], "saveTemplateAs": payload}),
              client.post(f"{P}/arenas/{A}/sponsor-campaigns/preview", headers=root, json={"frameId": payload, "courtId": payload}),
              client.post(f"{P}/arenas/{A}/personalization/apply", headers=root, json={"frameId": payload, "mode": "default", "courtIds": [payload], "dryRun": True}),
              client.post(f"{P}/arenas/{A}/personalization/apply", headers=root, json={"frameId": f["id"], "mode": payload, "dryRun": True}),
              client.post(f"{P}/arenas/{A}/personalization/apply", headers=root, json={"frameId": f["id"], "mode": "schedule", "start": payload, "end": payload, "dryRun": True}),
              client.post(f"{P}/arenas/{A}/personalization/sync-request", headers=root, json={"courtIds": [payload]}),
              client.post(f"{P}/arenas/{A}/personalization/test-render", headers=root, json={"courtId": payload}),
              client.post(f"{P}/frames/{f['id']}/duplicate", headers=root, json={"name": payload}),
              upload(client, root, s["id"], payload.encode("utf-8", "ignore") or b"x", name=payload[:50] or "x")):
        clean(r)
    db = SessionLocal()
    assert db.query(func.count(User.id)).scalar() == users_before
    assert db.query(func.count(AdSponsor.id)).scalar() >= 1                                    # tabelas intactas
    camps = db.query(AdCampaign).all()
    assert len(camps) <= 1                                                                      # só a campanha com `notes` hostil (texto literal) pode existir
    for c in camps:
        assert c.notes == payload.strip() and c.sponsor_id == s["id"]
    for sp in db.query(AdSponsor):
        assert sp.arena_id == A and (sp.name == "Aura Odontologia" or sp.name == payload.strip())
    db.close()


def test_hostile_text_that_is_accepted_is_returned_as_inert_json_text(client, world, H):
    root = H("root")
    payload = "'; DROP TABLE ad_sponsors;-- \"quote\""
    r = client.post(f"{P}/arenas/{world.A.id}/sponsors", headers=root, json={"name": payload})
    assert r.status_code in (201, 422)
    if r.status_code == 201:
        got = client.get(f"{P}/sponsors/{r.json()['id']}", headers=root).json()
        assert got["name"] == payload.strip() and r.headers["content-type"].startswith("application/json")
    assert client.get(f"{P}/arenas/{world.A.id}/sponsors", headers=root).status_code == 200       # tabela continua existindo
