"""Authentication & first-run setup routes (FIXES 6.1).

Moved verbatim out of app.py. The handler bodies are unchanged except:
* ``@app.route`` → ``@auth_bp.route``;
* ``url_for("login")`` etc. now use the blueprint-qualified endpoint
  (``auth.login``) — the endpoint name changes when a view moves into a
  blueprint, but templates navigate via hardcoded paths so only Python
  ``url_for`` calls are affected (all updated here and in app.py);
* the ``_setup_required`` module global is read/cleared through
  ``app.is_setup_required()`` / ``app.clear_setup_required()`` so the flag's
  owner stays in app.py (a ``global`` here would target *this* module).

Shared helpers are imported from app at blueprint-import time (bottom of
app.py), by which point app's module namespace is fully populated.
"""

import base64
import io
import re
import time

from flask import (Blueprint, abort, jsonify, redirect, render_template,
                   request, session, url_for)
from flask_login import current_user, login_required, login_user, logout_user
from flask_wtf.csrf import CSRFError

from app import (
    _LOGIN_COOLDOWN, _TOTP_AVAILABLE, _consume_recovery_code,
    _generate_recovery_codes, _is_rate_limited, _is_rate_limited_user,
    _login_attempts, _login_attempts_user, _needs_rehash, _record_attempt,
    _record_attempt_user, _safe_next, _store_recovery_codes, _translations,
    _user_from_row, _user_key, _validate_password, check_password_hash,
    clear_setup_required, generate_password_hash, get_db, get_language,
    is_setup_required, pyotp, qrcode,
)

auth_bp = Blueprint("auth", __name__)

PENDING_SECONDS = 600   # password accepted: the code has to follow within 10 min


def _t():
    return _translations.get(get_language(), _translations["DE"])


def _clean_code(code):
    """A code as typed or pasted: authenticator apps show "123 456"."""
    return re.sub(r"[\s-]", "", code or "")


def _pending_uid():
    """The user whose password was just accepted and whose code is still
    due, or None."""
    uid = session.get("pending_user_id")
    if uid and time.time() - session.get("pending_at", 0) <= PENDING_SECONDS:
        return uid
    return None


def _drop_pending():
    for k in ("pending_user_id", "pending_user_next", "pending_at"):
        session.pop(k, None)


@auth_bp.app_errorhandler(CSRFError)
def csrf_failed(e):
    """The form token is older than an hour (page left open, app back from
    the background) or from an earlier session. The sign-in pages come back
    with a fresh form instead of a bare "Bad Request", JSON callers get a
    text they can show. Nobody is signed in by a stale form."""
    msg = _t()["page_stale"]
    if request.endpoint in ("auth.login", "auth.login_totp"):
        if request.endpoint == "auth.login_totp" and _pending_uid():
            return render_template("login.html", error=msg, step="code", username=_pending_username()), 400
        return render_template("login.html", error=msg, step="password",
                               username=request.form.get("username", "")), 400
    if request.is_json or request.path.startswith("/api/"):
        return jsonify({"error": msg, "stale": True}), 400
    return e.get_response()


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    error = None
    if request.method == "GET":
        # The installed app restarts when the user switches to the
        # authenticator app and comes back: with the password already
        # accepted it returns to the code step. "?new=1" (the back link of
        # the code step) starts over.
        if request.args.get("new"):
            _drop_pending()
        elif _pending_uid():
            return redirect(url_for("auth.login_totp"))
    if request.method == "POST":
        ip = request.remote_addr
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        # Always evaluate both checks (no short-circuit) so that the username
        # entries are also cleaned of expired timestamps on every POST (no leak).
        ip_limited = _is_rate_limited(ip)
        user_limited = _is_rate_limited_user(username)
        # Block as soon as ONE threshold is hit: the IP limit remains the
        # existing hard protection (also against many usernames from a single
        # IP), the username limit is added on top against brute-force across
        # rotating IPs. A plain AND would defeat the IP protection as soon as the
        # attacker stays below the threshold per username.
        if ip_limited or user_limited:
            # Remaining time from whichever counter is active (max), defensive
            # against empty lists — with only user_limited, _login_attempts[ip]
            # can be empty.
            waits = []
            if ip_limited and _login_attempts.get(ip):
                waits.append(_LOGIN_COOLDOWN - (time.time() - _login_attempts[ip][0]))
            ukey = _user_key(username)
            if user_limited and _login_attempts_user.get(ukey):
                waits.append(_LOGIN_COOLDOWN - (time.time() - _login_attempts_user[ukey][0]))
            remaining = int(max(waits)) if waits else _LOGIN_COOLDOWN
            lang = get_language()
            error = _translations.get(lang, _translations["DE"])["login_too_many_attempts"].format(s=max(remaining, 1))
            return render_template("login.html", error=error, step="password")

        db = get_db()
        row = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        db.close()

        if row and check_password_hash(row["password_hash"], password):
            # Auto-upgrade pbkdf2 → argon2 on successful login
            if _needs_rehash(row["password_hash"]):
                db2 = get_db()
                db2.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                            (generate_password_hash(password), row["id"]))
                db2.commit()
                db2.close()
            _login_attempts.pop(ip, None)  # Reset on success
            _login_attempts_user.pop(_user_key(username), None)  # likewise per username
            next_page = _safe_next(request.args.get("next", "/"))
            if row["totp_enabled"]:
                session["pending_user_id"] = row["id"]
                session["pending_user_next"] = next_page
                session["pending_at"] = time.time()
                return redirect(url_for("auth.login_totp"))
            user = _user_from_row(row)
            login_user(user, remember=True)
            session["auth_at"] = int(time.time())  # fresh sign-in (adding a passkey)
            return redirect(next_page)
        _record_attempt(ip)
        _record_attempt_user(username)
        lang = get_language()
        error = _translations.get(lang, _translations["DE"])["login_error"]

    return render_template("login.html", error=error, step="password",
                           username=request.form.get("username", "") if request.method == "POST" else "")


@auth_bp.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("auth.login"))


# ── TOTP Login ────────────────────────────────────────────────

@auth_bp.route("/login/totp", methods=["GET", "POST"])
def login_totp():
    uid = _pending_uid()
    if not uid:
        took_too_long = "pending_user_id" in session
        _drop_pending()
        if took_too_long:
            return render_template("login.html", step="password", error=_t()["login_step_expired"])
        return redirect(url_for("auth.login"))
    error = None
    if request.method == "POST":
        totp_key = "totp:%s" % uid
        # Brute-force protection for the second factor (unlike /login, previously
        # entirely unprotected — valid_window=1 accepts 3 time windows). Too many
        # attempts -> discard pending session, force password login.
        if _is_rate_limited_user(totp_key):
            _drop_pending()
            _login_attempts_user.pop(_user_key(totp_key), None)
            lang = get_language()
            return render_template("login.html", step="password",
                                   error=_translations.get(lang, _translations["DE"])["login_too_many_attempts_relogin"])
        code = _clean_code(request.form.get("code"))
        db = get_db()
        row = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        verified = False
        if row and _TOTP_AVAILABLE:
            # Try TOTP code first (6 digits)
            if row["totp_secret"] and pyotp.TOTP(row["totp_secret"]).verify(code, valid_window=1):
                verified = True
            # Try recovery code (8 hex chars)
            elif len(code) == 8 and _consume_recovery_code(db, uid, code):
                verified = True
        db.close()
        if verified:
            _login_attempts_user.pop(_user_key(totp_key), None)  # Reset on success
            user = _user_from_row(row)
            login_user(user, remember=True)
            session["auth_at"] = int(time.time())  # fresh sign-in (adding a passkey)
            next_page = _safe_next(session.get("pending_user_next", "/"))
            _drop_pending()
            return redirect(next_page)
        _record_attempt_user(totp_key)
        lang = get_language()
        error = _translations.get(lang, _translations["DE"])["totp_invalid_code"]
    # Same page and form as the password step, user name still in a visible
    # read-only "username" field, password field gone, code field
    # "one-time-code": Apple Passwords then offers the code stored in the SAME
    # entry as the password (a hidden user name field is ignored).
    return render_template("login.html", error=error, step="code", username=_pending_username())


def _pending_username():
    """The user name of the login in progress (shown read-only in the code step)."""
    uid = _pending_uid()
    if not uid:
        return ""
    db = get_db()
    row = db.execute("SELECT username FROM users WHERE id = ?", (uid,)).fetchone()
    db.close()
    return row["username"] if row else ""


# ── First-run Setup ───────────────────────────────────────────

@auth_bp.route("/setup", methods=["GET", "POST"])
def setup():
    # Closed for every method once an account exists, not only for GET.
    if not is_setup_required():
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        return abort(404)
    if request.method == "GET":
        return render_template("setup.html", error=None)

    # POST
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    password_confirm = request.form.get("password_confirm", "")

    lang = get_language()
    _t = _translations.get(lang, _translations["DE"])
    if not username:
        return render_template("setup.html", error=_t["setup_username_empty"])
    pw_err = _validate_password(password)
    if pw_err:
        return render_template("setup.html", error=pw_err)
    if password != password_confirm:
        return render_template("setup.html", error=_t["setup_passwords_mismatch"])

    language = request.form.get("language", "DE").upper()
    if language not in ("DE", "EN"):
        language = "DE"

    db = get_db()
    # The database decides, not the flag alone: two setup requests at the same
    # moment must not both create an admin.
    created = db.execute(
        "INSERT INTO users (username, password_hash, is_admin) "
        "SELECT ?, ?, 1 WHERE NOT EXISTS (SELECT 1 FROM users)",
        (username, generate_password_hash(password)),
    ).rowcount
    if not created:
        db.rollback()
        db.close()
        clear_setup_required()
        return redirect(url_for("auth.login"))
    db.execute(
        "INSERT INTO settings (key, value) VALUES ('language', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (language,),
    )
    db.commit()
    row = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    db.close()
    clear_setup_required()
    user = _user_from_row(row)
    login_user(user, remember=True)
    session["auth_at"] = int(time.time())  # fresh sign-in (adding a passkey)
    return redirect(url_for("auth.setup_2fa"))


@auth_bp.route("/setup/2fa", methods=["GET", "POST"])
def setup_2fa():
    if not current_user.is_authenticated:
        return redirect(url_for("auth.login"))
    if not _TOTP_AVAILABLE:
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "skip":
            return redirect(url_for("dashboard"))
        code = _clean_code(request.form.get("code"))
        # Prefer hidden-field secret (works on iOS Safari where session cookies may be lost)
        secret = request.form.get("secret", "").strip() or session.get("pending_totp_secret")
        if secret and pyotp.TOTP(secret).verify(code, valid_window=1):
            db = get_db()
            db.execute("UPDATE users SET totp_secret = ?, totp_enabled = 1 WHERE id = ?",
                       (secret, current_user.id))
            # Generate and store recovery codes
            codes = _generate_recovery_codes()
            _store_recovery_codes(db, current_user.id, codes)
            db.close()
            session.pop("pending_totp_secret", None)
            session["show_recovery_codes"] = codes
            return redirect(url_for("auth.show_recovery_codes"))
        # Invalid code — keep same secret to avoid QR mismatch
        lang = get_language()
        error = _translations.get(lang, _translations["DE"])["totp_invalid_code"]
        secret = (request.form.get("secret", "").strip()
                  or session.get("pending_totp_secret")
                  or pyotp.random_base32())
        session["pending_totp_secret"] = secret
        totp = pyotp.TOTP(secret)
        uri = totp.provisioning_uri(name=current_user.username, issuer_name="IDmate")
        img = qrcode.make(uri)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        qr_b64 = base64.b64encode(buf.getvalue()).decode()
        return render_template("setup_2fa.html", qr_b64=qr_b64, secret=secret, error=error, otpauth_uri=uri)

    # GET
    secret = pyotp.random_base32()
    session["pending_totp_secret"] = secret
    totp = pyotp.TOTP(secret)
    uri = totp.provisioning_uri(name=current_user.username, issuer_name="IDmate")
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    qr_b64 = base64.b64encode(buf.getvalue()).decode()
    return render_template("setup_2fa.html", qr_b64=qr_b64, secret=secret, error=None, otpauth_uri=uri)


@auth_bp.route("/setup/recovery-codes")
@login_required
def show_recovery_codes():
    codes = session.pop("show_recovery_codes", None)
    if not codes:
        return redirect(url_for("dashboard"))
    return render_template("recovery_codes.html", codes=codes)


@auth_bp.route("/api/user/2fa/disable", methods=["POST"])
@login_required
def disable_2fa():
    data = request.get_json(silent=True, force=True) or {}
    uid = data.get("user_id", current_user.id)
    lang = get_language()
    _t = _translations.get(lang, _translations["DE"])
    # Only admin can disable for others
    if uid != current_user.id and not current_user.is_admin:
        return jsonify({"error": _t["err_no_permission"]}), 403
    # Self-deactivation requires re-authentication (password OR a valid TOTP
    # code) — otherwise a hijacked session (or XSS) could silently remove the
    # second factor. An admin disabling it for others is exempt.
    if uid == current_user.id:
        pw = data.get("password") or ""
        code = _clean_code(data.get("code"))
        db = get_db()
        row = db.execute("SELECT * FROM users WHERE id = ?", (current_user.id,)).fetchone()
        ok = bool(pw) and row is not None and check_password_hash(row["password_hash"], pw)
        if (not ok) and code and _TOTP_AVAILABLE and row is not None and row["totp_secret"]:
            ok = pyotp.TOTP(row["totp_secret"]).verify(code, valid_window=1)
        db.close()
        if not ok:
            return jsonify({"error": _t["reauth_pw_or_2fa_required"], "reauth": True}), 403
    db = get_db()
    db.execute("UPDATE users SET totp_secret = NULL, totp_enabled = 0 WHERE id = ?", (uid,))
    db.commit()
    db.close()
    return jsonify({"ok": True})
