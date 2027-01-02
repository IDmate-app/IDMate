"""Personal and secret settings are encrypted whichever way the key is set, and stored values stay readable."""
import json

import pytest
import two_vehicles as tv

pytest.importorskip("cryptography")
import settings_crypto as sc


def _raw(db, key):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row and row[0]


def _put(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    db.commit()


@pytest.fixture
def env_key(db, monkeypatch):
    """SECRET_KEY in the environment, none in the database: the recommended set-up."""
    import config
    monkeypatch.setattr(config, "SECRET_KEY", "e" * 64)
    db.execute("DELETE FROM settings WHERE key = 'secret_key'")
    db.commit()


def test_saved_encrypted_with_the_key_of_the_environment(app_module, db, monkeypatch, env_key):
    from blueprints import teslamate_admin
    tv.offline(monkeypatch)
    tv.fill(db)
    monkeypatch.setattr(teslamate_admin, "start_teslamate", lambda: None)
    c = tv.client(app_module, tv.ADMIN)
    body = {"device": tv.DEV1, "host": "broker.example", "user": "u", "password": "my-password"}
    assert c.post("/api/admin/teslamate", json=body, base_url=tv.BASE).status_code == 200
    assert c.post("/api/settings", json={"invoice_sender": "my-address"}, base_url=tv.BASE).status_code == 200
    stored = json.dumps([tuple(r) for r in db.execute("SELECT key, value FROM settings")])
    assert "my-password" not in stored and "my-address" not in stored
    assert c.get("/api/settings", base_url=tv.BASE).get_json()["invoice_sender"] == "my-address"


def test_start_encrypts_plain_values_and_brings_old_ones_to_the_new_key(app_module, db, env_key):
    import config
    new, config.SECRET_KEY = config.SECRET_KEY, ""
    _put(db, "secret_key", "d" * 64)
    _put(db, "invoice_sender", sc._encrypt_setting(sc._settings_fernet(), "from the database key"))
    config.SECRET_KEY = new
    _put(db, "invoice_intro", "plain")
    _put(db, "invoice_data_info", "")
    _put(db, "language", "EN")
    other = sc._fernet("x" * 64).encrypt(b"lost").decode()
    _put(db, "tibber_token", other)
    assert sc._decrypt_setting(sc._settings_fernet(), _raw(db, "invoice_sender")) == "from the database key"
    for _ in range(2):
        sc.encrypt_stored(db)
        db.execute("DELETE FROM settings WHERE key = 'secret_key'")     # not needed any more
        db.commit()
        f = sc._settings_fernet()
        assert sc._decrypt_setting(f, _raw(db, "invoice_sender")) == "from the database key"
        assert _raw(db, "invoice_intro") != "plain" and sc._decrypt_setting(f, _raw(db, "invoice_intro")) == "plain"
        assert _raw(db, "tibber_token") == other and _raw(db, "language") == "EN" and _raw(db, "invoice_data_info") == ""


def test_nothing_is_saved_in_plain_text_without_a_key(app_module, db, monkeypatch, env_key):
    import config
    monkeypatch.setattr(config, "SECRET_KEY", "")
    tv.offline(monkeypatch)
    tv.fill(db)
    r = tv.client(app_module, tv.ADMIN).post("/api/settings", json={"invoice_sender": "my-address"}, base_url=tv.BASE)
    assert r.status_code == 503 and "SECRET_KEY" in r.get_json()["error"] and not _raw(db, "invoice_sender")
