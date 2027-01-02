"""Telegrams of the stick: everything is stored, only what is from now becomes the live state, and only for vehicles."""
import hashlib
import struct
import time
import types

import pytest
import two_vehicles as tv

KEY = bytes(range(32))


def _telegram(ts, lat=48.1, soc=555):
    import telegram
    mask = (1 << 0) | (1 << 1) | (1 << 3)
    return telegram.encode(0x02, struct.pack("<IIiiH", mask, int(ts), int(lat * 1e6), int(11.1 * 1e6), soc), KEY, bytes(16))


@pytest.fixture
def stick(app_module, db, monkeypatch):
    import config
    import paho.mqtt.client as mqtt
    import second_source
    monkeypatch.setattr(second_source.SecondSource, "loop", lambda self: None)     # no thread left behind for the next test
    tv.offline(monkeypatch)
    tv.fill(db)
    made, stored, timers, receipts = [], [], [], []

    class Client:
        def __init__(self, *a, **k):
            made.append(self)

        def publish(self, topic, payload, qos, retain):
            receipts.append((topic, payload, qos, retain, len(stored)))
            return types.SimpleNamespace(rc=0)

        def connect(self, *a):
            raise SystemExit                        # leave the endless loop

    monkeypatch.setattr(mqtt, "Client", Client)
    monkeypatch.setattr(config, "MQTT_AES_KEY", KEY.hex())
    monkeypatch.setattr(config, "INFLUX_TOKEN", "x")
    monkeypatch.setattr(app_module, "influx_write_v", lambda w, device, values, ts: stored.append((device, ts)))
    monkeypatch.setattr(app_module, "reset_device_timer", timers.append)
    app_module._state_cache.clear()
    with pytest.raises(SystemExit):
        app_module.background_mqtt()

    def send(ts, device=tv.DEV1, **values):
        raw = _telegram(ts, **values)
        made[0].on_message(None, None, types.SimpleNamespace(payload=raw, topic=f"tele/{device}/data", qos=0))
        return app_module._state_cache.get(device, {}).get("lat")
    def deliver(raw, topic=f"tele/{tv.DEV1}/data"):
        made[0].on_message(made[0], None, types.SimpleNamespace(payload=raw, topic=topic, qos=1))
    yield types.SimpleNamespace(send=send, stored=stored, timers=timers, state=app_module._state_cache,
                                deliver=deliver, receipts=receipts, client=made[0])
    app_module._state_cache.clear()


def test_values_kept_during_a_radio_gap_are_stored_but_not_live(stick):
    now = int(time.time())
    assert stick.send(now, lat=48.1) == pytest.approx(48.1)
    for age in (3 * 86400, 3600, 60):
        assert stick.send(now - age, lat=50.5) == pytest.approx(48.1)
    assert stick.stored == [(tv.DEV1, now), (tv.DEV1, now - 3 * 86400), (tv.DEV1, now - 3600), (tv.DEV1, now - 60)]
    assert len(stick.timers) == 4                   # a trip can come out of them: the search runs as always


def test_old_values_first_then_the_new_one(stick):
    now = int(time.time())
    assert stick.send(now - 7200, lat=50.5) is None
    assert stick.send(now - 5, lat=48.2) == pytest.approx(48.2)
    assert stick.send(now - 5, lat=48.2, soc=560) == pytest.approx(48.2)


def test_a_time_far_ahead_is_not_the_current_state(stick):
    now = int(time.time())
    assert stick.send(now + 6 * 3600, lat=50.5) is None and len(stick.stored) == 1
    assert stick.send(now + 120, lat=48.3) == pytest.approx(48.3)           # a clock that is a little fast
    assert stick.send(now + 1, lat=48.4) == pytest.approx(48.4)             # does not lock out the right one


def test_devices_without_a_vehicle_are_only_stored(stick):
    now = int(time.time())
    for i in range(20):
        assert stick.send(now, device=f"unknown-{i}") is None
    assert len(stick.stored) == 20 and not stick.timers and not stick.state


def test_without_any_vehicle_the_configured_device_is_live(app_module, db):
    import config
    from live_filter import LiveFilter
    live = LiveFilter(app_module.get_db)
    assert live.known(config.INFLUX_DEVICE) and not live.known("other")
    assert LiveFilter(lambda: 1 / 0).known("other")                          # database not readable: nothing gets lost


def test_the_example_key_is_reported(tmp_path):
    from test_deployment import _python
    assert "example key" in _python("import config", tmp_path, MQTT_AES_KEY="0" * 64).stderr
    assert "example key" not in _python("import config", tmp_path, MQTT_AES_KEY=KEY.hex()).stderr


def test_mqtt_tls_verifies_the_broker(app_module, monkeypatch):
    import config
    import paho.mqtt.client as mqtt
    import ssl

    monkeypatch.setattr(config, "MQTT_TLS", True)
    monkeypatch.setattr(config, "INFLUX_TOKEN", "")
    monkeypatch.setattr("stick_cfg.set_client", lambda client: None)

    def verify(client, *args):
        assert client._ssl_context
        assert client._ssl_context.verify_mode == ssl.CERT_REQUIRED
        assert client._ssl_context.check_hostname and not client._tls_insecure
        raise SystemExit

    monkeypatch.setattr(mqtt.Client, "connect", verify)
    with pytest.raises(SystemExit):
        app_module.background_mqtt()


def test_receipt_only_after_storage_and_for_this_attempt(stick, app_module, monkeypatch):
    import telegram
    ts = int(time.time())
    raw = _telegram(ts)
    with monkeypatch.context() as m:
        m.setattr(app_module, "influx_write_v", lambda *args: IOError("offline"))
        stick.deliver(raw)
    for invalid in (b"", b"bad", _telegram(1), telegram.encode(2, struct.pack("<II", 0, ts), KEY, bytes(16)),
                    telegram.encode(16, b'{"fw":"1.0"}', KEY, bytes(16))):
        stick.deliver(invalid)
    assert stick.receipts == []
    retry = telegram.encode(2, telegram.decrypt(raw, KEY), KEY, bytes(range(16)))
    for frame in (raw, retry):
        stick.deliver(frame)
    assert stick.stored == [(tv.DEV1, ts)] * 2
    assert stick.receipts == [(f"tele/{tv.DEV1}/ack", hashlib.sha256(frame).hexdigest(), 1, False, i)
                              for i, frame in enumerate((raw, retry), 1)]


@pytest.fixture
def pair(monkeypatch, request, db):
    import second_source
    monkeypatch.setattr(second_source, "senders", lambda db: {"mate": tv.DEV1})
    return request.getfixturevalue("stick")


def test_second_source_is_confirmed_kept_apart_and_live_only_without_the_stick(pair, db):
    import second_source
    now = int(time.time())
    raw = _telegram(now, lat=48.1)
    pair.deliver(raw, "tele/mate/data")
    assert pair.receipts[-1][:2] == ("tele/mate/ack", hashlib.sha256(raw).hexdigest())
    assert not pair.stored and not pair.timers and tv.DEV1 not in pair.state            # the stick gets its time first
    assert db.execute("SELECT device, ts, state FROM second_rows").fetchall()[0][:] == (tv.DEV1, now, "new")
    second_source.current()._started -= 200
    pair.deliver(_telegram(now + 1, lat=48.2), "tele/mate/data")
    assert pair.state[tv.DEV1]["lat"] == pytest.approx(48.2) and pair.timers == [tv.DEV1]
    pair.deliver(_telegram(now + 2, lat=48.3))                                          # the stick is back
    pair.deliver(_telegram(now + 3, lat=48.4), "tele/mate/data")
    assert pair.state[tv.DEV1]["lat"] == pytest.approx(48.3) and pair.stored == [(tv.DEV1, now + 2)]


def test_refused_sign_in_is_not_taken_for_a_connection(stick, app_module, caplog):
    seen = []
    stick.client.on_connect(types.SimpleNamespace(subscribe=lambda *a, **k: seen.append(a)), None, None,
                            types.SimpleNamespace(is_failure=True))
    assert not seen and not app_module._mqtt_connected and "refused" in caplog.text
