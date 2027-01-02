"""Personal and secret settings are stored encrypted. The key comes from SECRET_KEY, or from the one generated into the
database when that is empty."""
import base64
import hashlib
import logging
import sqlite3

import config

try:
    from cryptography.fernet import Fernet, InvalidToken, MultiFernet
except ImportError:
    Fernet = None

log = logging.getLogger("triplog.app")

ENCRYPTED_SETTINGS = {
    "invoice_sender", "invoice_recipient", "invoice_intro",
    "invoice_meter_text", "invoice_meter_info", "invoice_tariff_ref",
    "invoice_data_info",
    # Home Assistant export read-token — a secret, stored encrypted at rest.
    "ha_export_token",
    "tibber_token", "teslamate_mqtt",
}

# Never part of the general settings API: each of them has its own admin route or none.
SECRET_SETTINGS = {"secret_key", "ha_export_token", "tibber_token", "teslamate_mqtt"}


class NoEncryption(RuntimeError):
    """Nothing is stored in plain text instead; answered by app.no_encryption."""


def _fernet(key):
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def _keys():
    """SECRET_KEY if set, then the key in the database."""
    try:
        db = sqlite3.connect(config.DB_PATH, timeout=10)
        try:
            row = db.execute("SELECT value FROM settings WHERE key='secret_key'").fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        log.exception("key for the settings could not be read")
        row = None
    return [k for k in (config.SECRET_KEY, row[0] if row else "") if k]


def _settings_fernet():
    """Encrypts with the first key and reads what was written with either. None: no key."""
    keys = _keys() if Fernet else []
    return MultiFernet([_fernet(k) for k in keys]) if keys else None


def _encrypt_setting(f, value):
    if f is None:
        raise NoEncryption("no key for the settings")
    return f.encrypt(value.encode()).decode()


def _decrypt_setting(f, value):
    if f is None:
        return value
    try:
        return f.decrypt(value.encode()).decode()
    except Exception:
        return value  # Not yet encrypted or wrong key


def encrypt_stored(db):
    """At start-up: encrypt values that are still plain text, and bring those written with the key in the database to
    SECRET_KEY. A value of an unknown key stays as it is."""
    f = _settings_fernet()
    if f is None:
        return
    newest = _fernet(_keys()[0])
    marks = ",".join("?" * len(ENCRYPTED_SETTINGS))
    for key, value in db.execute(f"SELECT key, value FROM settings WHERE key IN ({marks})", sorted(ENCRYPTED_SETTINGS)).fetchall():
        if not value:
            continue
        try:
            newest.decrypt(value.encode())
            continue
        except InvalidToken:
            pass
        try:
            new = f.rotate(value.encode()).decode()
        except InvalidToken:
            if value.startswith("gAAAA"):
                log.warning("Setting %s was encrypted with another SECRET_KEY and cannot be read — enter it again", key)
                continue
            new = _encrypt_setting(f, value)
        db.execute("UPDATE settings SET value = ? WHERE key = ? AND value = ?", (new, key, value))
    db.commit()
