"""Signed-in sessions and the checks around the sign-in.

Every sign-in gets its own random session id. The cookies carry "<user id>.<session id>", the database keeps its hash,
so a sign-out or a new password ends the session on the server too. Cookies from before this table ("<user id>") stay
valid until OLD_SESSIONS_KEY and are renewed on the next page view."""
import hashlib
import hmac
import secrets
import sqlite3
import time

from flask import current_app, request, session
from flask_login import current_user, login_user

OLD_SESSIONS_KEY = "old_sessions_until"
TOUCH_SECONDS = 3600            # how often "last seen" is written
CODE_TRIES, CODE_LOCK_SECONDS = 5, 900
CODES_SECONDS = 600             # recovery codes wait this long for their page
_failed = {}                    # {user id: [time of a wrong code or password, ...]}
_recovery = {}                  # {key in the session: (time, codes)}


# ── Sessions ──────────────────────────────────────────────────

def _hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _lifetime():
    return int(current_app.config["REMEMBER_COOKIE_DURATION"].total_seconds())


def sign_in(row, fresh=True):
    """Sign the user of this row in on this browser. *fresh*: password or passkey was just given."""
    from app import _user_from_row, get_db
    user, now = _user_from_row(row), int(time.time())
    user.session_key = secrets.token_urlsafe(24)
    db = get_db()
    db.execute("DELETE FROM user_sessions WHERE seen_at < ?", (now - _lifetime(),))
    db.execute("INSERT INTO user_sessions (key_hash, user_id, created_at, seen_at) VALUES (?, ?, ?, ?)",
               (_hash(user.session_key), user.id, now, now))
    db.commit()
    db.close()
    login_user(user, remember=True)
    if fresh:
        session["auth_at"] = now


def find(db, cookie_id):
    """(row of the user, session key or None) for the id in a cookie, or (None, None)."""
    uid, _, key = str(cookie_id).partition(".")
    row = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    if not row:
        return None, None
    now = int(time.time())
    if not key:
        until = db.execute("SELECT value FROM settings WHERE key = ?", (OLD_SESSIONS_KEY,)).fetchone()
        ok = not row["old_sessions_ended"] and until and now < int(until["value"])
        return (row, None) if ok else (None, None)
    known = db.execute("SELECT seen_at FROM user_sessions WHERE key_hash = ? AND user_id = ?", (_hash(key), uid)).fetchone()
    if not known or known["seen_at"] < now - _lifetime():
        return None, None
    if known["seen_at"] < now - TOUCH_SECONDS:
        try:
            db.execute("UPDATE user_sessions SET seen_at = ? WHERE key_hash = ?", (now, _hash(key)))
            db.commit()
        except sqlite3.OperationalError:        # database busy: the next request writes it
            pass
    return row, key


def end(db, user):
    """End this one session (sign-out), and the cookies from before session ids."""
    if user.session_key:
        db.execute("DELETE FROM user_sessions WHERE key_hash = ?", (_hash(user.session_key),))
    db.execute("UPDATE users SET old_sessions_ended = 1 WHERE id = ?", (user.id,))
    db.commit()


def end_all(db, user_id):
    """End every session of the user."""
    db.execute("DELETE FROM user_sessions WHERE user_id = ?", (user_id,))
    db.execute("UPDATE users SET old_sessions_ended = 1 WHERE id = ?", (user_id,))
    db.commit()


def end_others(db, user):
    """End all sessions of the current user and give this browser a new one: a copy of its cookie ends as well."""
    end_all(db, user.id)
    sign_in(db.execute("SELECT * FROM users WHERE id = ?", (user.id,)).fetchone(), fresh=False)


def renew_old():
    """Give a browser with a cookie from before session ids its own session, on a page view."""
    if (request.method == "GET" and "text/html" in request.headers.get("Accept", "")
            and request.endpoint != "auth.logout" and not current_user.session_key):
        from app import get_db
        db = get_db()
        row = db.execute("SELECT * FROM users WHERE id = ?", (current_user.id,)).fetchone()
        db.close()
        sign_in(row, fresh=False)


# ── Second factor ─────────────────────────────────────────────

def take_code(db, row, code):
    """True for a current code of the authenticator app. Each code counts once."""
    try:
        import pyotp
    except ImportError:
        return False
    if not row or not row["totp_secret"] or not code:
        return False
    totp = pyotp.TOTP(row["totp_secret"])
    now = int(time.time()) // totp.interval
    for step in (now - 1, now, now + 1):
        if hmac.compare_digest(totp.generate_otp(step).encode(), str(code).encode()):
            used = db.execute("UPDATE users SET totp_last_step = ? WHERE id = ? AND COALESCE(totp_last_step, 0) < ?",
                              (step, row["id"], step)).rowcount
            db.commit()
            return used == 1
    return False


def locked_for(user_id):
    """Seconds until another code or password of this user is checked, 0 = now. Kept on the server: a new sign-in
    attempt does not reset it."""
    now = time.time()
    tries = [t for t in _failed.get(user_id, []) if now - t < CODE_LOCK_SECONDS]
    if not tries:
        _failed.pop(user_id, None)
        return 0
    _failed[user_id] = tries
    return int(tries[-CODE_TRIES] + CODE_LOCK_SECONDS - now) + 1 if len(tries) >= CODE_TRIES else 0


def failed(user_id):
    _failed.setdefault(user_id, []).append(time.time())


def passed(user_id):
    _failed.pop(user_id, None)


def confirm(db, row, password="", code=""):
    """Password or current code again before a sensitive change -> None or the key of the error text."""
    from app import check_password_hash
    if not password and not code:
        return "reauth_pw_or_2fa_required"
    if locked_for(row["id"]):
        return "err_too_many_tries"
    if (password and check_password_hash(row["password_hash"], password)) or take_code(db, row, code):
        passed(row["id"])
        return None
    failed(row["id"])
    return "reauth_pw_or_2fa_required"


# ── Recovery codes on their way to the page ───────────────────

def keep_codes(codes):
    """Shown once on the next page; the session cookie only gets a key, not the codes."""
    now = time.time()
    for k in [k for k, v in _recovery.items() if now - v[0] > CODES_SECONDS]:
        _recovery.pop(k, None)
    session["recovery_key"] = key = secrets.token_urlsafe(16)
    _recovery[key] = (now, codes)


def take_codes():
    kept = _recovery.pop(session.pop("recovery_key", ""), None)
    return kept[1] if kept and time.time() - kept[0] <= CODES_SECONDS else None
