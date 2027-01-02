"""The debug pages show foreign text (MQTT topic and payload, device ids, field names) as text."""
import re

import two_vehicles as tv

MARKUP = '<b id="markup">x</b>'


def test_debug_page_escapes_device_ids(app_module, db, monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_DEBUG", True)
    tv.offline(monkeypatch)
    tv.fill(db)
    db.execute("UPDATE vehicles SET device = ? WHERE id = 2", (MARKUP,))
    db.commit()
    r = tv.client(app_module, tv.ADMIN).get("/debug", base_url=tv.BASE, query_string={"device": tv.DEV1})
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert MARKUP not in html and "&lt;b id=&#34;markup&#34;&gt;" in html


def test_debug_page_escapes_date_fields(app_module, db, monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_DEBUG", True)
    tv.offline(monkeypatch)
    tv.fill(db)
    r = tv.client(app_module, tv.ADMIN).get("/debug", base_url=tv.BASE,
                                            query_string={"device": tv.DEV1, "from": '2026-07-01"00:00'})
    assert 'value="2026-07-01"00:00"' not in r.get_data(as_text=True)


def test_mqtt_monitor_sets_messages_as_text(app_module, db, monkeypatch):
    import config
    monkeypatch.setattr(config, "ENABLE_DEBUG", True)
    tv.fill(db)
    html = tv.client(app_module, tv.ADMIN).get("/mqtt-monitor", base_url=tv.BASE).get_data(as_text=True)
    script = re.search(r"<script nonce=.*?async function refresh.*?</script>", html, re.S).group(0)
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script
    assert "td.textContent" in script
