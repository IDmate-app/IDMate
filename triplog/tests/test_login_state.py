"""Sessions end on the server, each code of the second factor counts once, and wrong codes lock for a while."""
import time

import pytest

pyotp = pytest.importorskip("pyotp")

BASE, WORD, NEW = "https://localhost", "Sup3r!secret", "An0ther!word"
SECRET = pyotp.random_base32()


@pytest.fixture
def mod(app_module, db, monkeypatch):
    import login_state
    for uid, name, admin, secret in ((1, "admin", 1, None), (2, "driver", 0, None), (3, "guarded", 0, SECRET)):
        db.execute("INSERT INTO users (id, username, password_hash, is_admin, totp_secret, totp_enabled) VALUES (?, ?, ?, ?, ?, ?)",
                   (uid, name, app_module.generate_password_hash(WORD), admin, secret, 1 if secret else 0))
    db.commit()
    monkeypatch.setitem(app_module.app.config, "TESTING", True)
    monkeypatch.setitem(app_module.app.config, "WTF_CSRF_ENABLED", False)
    monkeypatch.setattr(app_module, "_setup_required", False)
    for store in (app_module._login_attempts, app_module._login_attempts_user, login_state._failed):
        store.clear()
    return app_module


def _login(mod, name, **data):
    c = mod.app.test_client()
    c.post("/login", data={"username": name, "password": WORD, **data}, base_url=BASE)
    return c


def _status(c):
    return c.get("/api/passkeys", base_url=BASE).status_code


def _copy(mod, c, cookie):
    other = mod.app.test_client()
    other.set_cookie(cookie, c.get_cookie(cookie).value, secure=True)
    return other


def _old_cookie(mod, uid):
    """A browser that signed in before sessions were kept in the database."""
    c = mod.app.test_client()
    with c.session_transaction(base_url=BASE) as s:
        s["_user_id"], s["_fresh"] = str(uid), True
    return c


@pytest.mark.parametrize("cookie", ["session", "remember_token"])
@pytest.mark.parametrize("by", ["sign-out", "own password", "password set by the admin", "sign out elsewhere"])
def test_session_ends_on_the_server(mod, cookie, by):
    c = _login(mod, "driver")
    copy = _copy(mod, c, cookie)
    assert _status(copy) == 200
    if by == "sign-out":
        c.post("/logout", base_url=BASE)
    elif by == "own password":
        assert c.post("/api/change-password", json={"old_password": WORD, "new_password": NEW}, base_url=BASE).status_code == 200
    elif by == "password set by the admin":
        assert _login(mod, "admin").post("/api/admin/users/2/password", json={"password": NEW}, base_url=BASE).status_code == 200
    else:
        assert _login(mod, "driver").post("/api/user/sessions/end-others", base_url=BASE).status_code == 200
    assert _status(copy) == 401


def test_a_new_password_ends_the_other_devices(mod):
    here, there = _login(mod, "driver"), _login(mod, "driver")
    assert here.post("/api/change-password", json={"old_password": WORD, "new_password": NEW}, base_url=BASE).status_code == 200
    assert _status(here) == 200 and _status(there) == 401


def test_sign_out_keeps_the_other_devices(mod):
    here, there = _login(mod, "driver"), _login(mod, "driver")
    assert here.post("/logout", base_url=BASE).headers["Clear-Site-Data"] == '"cache"'
    assert _status(here) == 401 and _status(there) == 200


def test_cookies_from_before_stay_valid_and_are_renewed(mod, db):
    c = _old_cookie(mod, 2)
    assert _status(c) == 200
    assert c.get("/profile", headers={"Accept": "text/html"}, base_url=BASE).status_code == 200
    with c.session_transaction(base_url=BASE) as s:
        assert s["_user_id"].startswith("2.")
    other = _old_cookie(mod, 2)
    c.post("/api/user/sessions/end-others", base_url=BASE)
    assert _status(c) == 200 and _status(other) == 401
    third = _old_cookie(mod, 1)
    db.execute("UPDATE settings SET value = ? WHERE key = 'old_sessions_until'", (str(int(time.time()) - 1),))
    db.commit()
    assert _status(third) == 401


def test_a_new_account_does_not_take_over_old_cookies(mod, db):
    admin = _login(mod, "admin")
    assert admin.post("/api/admin/users", json={"username": "later", "password": WORD}, base_url=BASE).status_code == 200
    uid = db.execute("SELECT id FROM users WHERE username = 'later'").fetchone()[0]
    assert _status(_old_cookie(mod, uid)) == 401


def test_an_unused_session_expires(mod, db):
    c = _login(mod, "driver")
    db.execute("UPDATE user_sessions SET seen_at = seen_at - 8 * 86400")
    db.commit()
    assert _status(c) == 401


def _wrong():
    return next(c for c in ("000000", "111111", "222222") if not pyotp.TOTP(SECRET).verify(c, valid_window=3))


def test_wrong_codes_lock_across_new_attempts(mod, monkeypatch):
    import login_state
    checked = []
    real = login_state.take_code
    monkeypatch.setattr(login_state, "take_code", lambda *a: checked.append(1) or real(*a))
    c = mod.app.test_client()
    for _ in range(3):
        c.post("/login", data={"username": "guarded", "password": WORD}, base_url=BASE)
        for _ in range(4):
            c.post("/login/totp", data={"code": _wrong()}, base_url=BASE)
    c.post("/login", data={"username": "guarded", "password": WORD}, base_url=BASE)
    html = c.post("/login/totp", data={"code": pyotp.TOTP(SECRET).now()}, base_url=BASE).get_data(as_text=True)
    assert len(checked) == login_state.CODE_TRIES and _status(c) == 401 and "15 Minuten" in html
    login_state._failed[3] = [t - login_state.CODE_LOCK_SECONDS for t in login_state._failed[3]]
    c.post("/login", data={"username": "guarded", "password": WORD}, base_url=BASE)
    c.post("/login/totp", data={"code": pyotp.TOTP(SECRET).now()}, base_url=BASE)
    assert _status(c) == 200


def test_a_code_counts_once(mod):
    code, got = pyotp.TOTP(SECRET).now(), []
    for _ in range(2):
        c = _login(mod, "guarded")
        c.post("/login/totp", data={"code": code}, base_url=BASE)
        got.append(_status(c))
    assert got == [200, 401]


def test_a_dropped_code_step_stays_dropped(mod):
    c = _login(mod, "guarded")
    copy = _copy(mod, c, "session")
    c.get("/login?new=1", base_url=BASE)
    copy.post("/login/totp", data={"code": pyotp.TOTP(SECRET).now()}, base_url=BASE)
    assert _status(copy) == 401


def _signed_in(mod):
    c = _login(mod, "guarded")
    c.post("/login/totp", data={"code": pyotp.TOTP(SECRET).now()}, base_url=BASE)
    assert _status(c) == 200
    return c


def test_replacing_the_second_factor_needs_the_password(mod, db):
    c, new = _signed_in(mod), pyotp.random_base32()

    def post(**extra):
        r = c.post("/setup/2fa", data={"secret": new, "code": pyotp.TOTP(new).now(), **extra}, base_url=BASE)
        return r, db.execute("SELECT totp_secret FROM users WHERE id = 3").fetchone()[0]

    assert 'name="confirm"' in c.get("/setup/2fa", base_url=BASE).get_data(as_text=True)
    assert post()[1] == SECRET and post(confirm="wrong")[1] == SECRET
    r, secret = post(confirm=WORD)
    assert secret == new and r.status_code == 302
    with c.session_transaction(base_url=BASE) as s:
        assert "show_recovery_codes" not in s                # a session cookie can be read
    import re
    html = c.get("/setup/recovery-codes", base_url=BASE).get_data(as_text=True)
    assert len(re.findall(r"\b[0-9A-F]{8}\b", html)) >= 10 and c.get("/setup/recovery-codes", base_url=BASE).status_code == 302


def test_first_second_factor_needs_no_password(mod, db):
    c, new = _login(mod, "driver"), pyotp.random_base32()
    assert 'name="confirm"' not in c.get("/setup/2fa", base_url=BASE).get_data(as_text=True)
    r = c.post("/setup/2fa", data={"secret": new, "code": pyotp.TOTP(new).now()}, base_url=BASE)
    assert r.headers["Location"].endswith("/setup/recovery-codes")
    assert db.execute("SELECT totp_enabled FROM users WHERE id = 2").fetchone()[0] == 1


def test_switching_off_compares_the_user_as_a_number(mod, db):
    db.execute("UPDATE users SET totp_secret = ?, totp_enabled = 1 WHERE id = 1", (SECRET,))
    db.commit()
    c = _old_cookie(mod, 1)
    for uid, want in (("1", 403), ("x", 400), (None, 400)):
        assert c.post("/api/user/2fa/disable", json={"user_id": uid}, base_url=BASE).status_code == want
    assert db.execute("SELECT totp_enabled FROM users WHERE id = 1").fetchone()[0] == 1
    assert c.post("/api/user/2fa/disable", json={"user_id": "3"}, base_url=BASE).status_code == 200


def test_wrong_passwords_of_a_signed_in_user_lock(mod):
    c = _login(mod, "driver")
    for _ in range(5):
        assert c.post("/api/change-password", json={"old_password": "wrong", "new_password": NEW}, base_url=BASE).status_code == 400
    assert c.post("/api/change-password", json={"old_password": WORD, "new_password": NEW}, base_url=BASE).status_code == 400
    assert _status(c) == 200


def test_unknown_names_are_checked_like_known_ones(mod, monkeypatch):
    import blueprints.auth as auth
    runs, real = [], auth.check_password_hash
    monkeypatch.setattr(auth, "check_password_hash", lambda h, p: runs.append(h[:10]) or real(h, p))
    for name in ("driver", "nobody"):
        _login(mod, name, password="wrong")
    assert len(runs) == 2 and runs[0] == runs[1]


@pytest.mark.parametrize("target", ["/\t/other.example", "/\n/other.example", "//other.example", "/\\other.example", "other", "", None, 5])
def test_next_page_is_on_this_server(app_module, target):
    assert app_module._safe_next(target) == "/"


@pytest.mark.parametrize("target", ["/", "/trips", "/trips?from=2026-07-01&to=2026-07-31", "/admin#places"])
def test_next_page_keeps_local_addresses(app_module, target):
    assert app_module._safe_next(target) == target


@pytest.mark.parametrize("url,method", [("/api/ha/vehicles", "GET"), ("/api/charge/reading", "POST"), ("/api/ha/targets", "GET"),
                                        ("/api/ha/state", "POST"), ("/api/v1/status", "GET")])
def test_unusual_characters_in_the_token_are_refused(mod, monkeypatch, url, method):
    import blueprints.ha_link
    import config
    monkeypatch.setattr(config, "CHARGE_WEBHOOK_TOKEN", "webhook-token")
    monkeypatch.setattr(mod, "_ha_export_token", lambda *a: "ha-token")
    monkeypatch.setattr(blueprints.ha_link, "_ha_export_token", lambda *a: "ha-token")
    r = mod.app.test_client().open(url, method=method, base_url=BASE, headers={"Authorization": "Bearer ä"},
                                   json={} if method == "POST" else None)
    assert r.status_code in (401, 403, 404)


def test_migration_runs_twice(app_module, db):
    import logging

    import migrations
    db.execute("UPDATE settings SET value = '5' WHERE key = 'old_sessions_until'")
    db.commit()
    for _ in range(2):
        migrations.m095_user_sessions(db, logging.getLogger("test"))
    assert db.execute("SELECT value FROM settings WHERE key = 'old_sessions_until'").fetchone()[0] == "5"


def test_logout_needs_a_form_token_and_pages_are_not_cached(mod, monkeypatch):
    c = _login(mod, "driver")
    monkeypatch.setitem(mod.app.config, "WTF_CSRF_ENABLED", True)
    assert c.get("/logout", base_url=BASE).status_code == 405
    assert c.post("/logout", base_url=BASE).status_code == 400
    for path in ("/profile", "/api/passkeys"):
        r = c.get(path, base_url=BASE)
        assert r.status_code == 200 and r.cache_control.no_store and r.cache_control.private
    r = c.post("/logout", base_url=BASE, headers={"Referer": BASE + "/profile"},
               data={"csrf_token": c.get_cookie("csrf_token").value})
    assert r.headers["Clear-Site-Data"] == '"cache"' and _status(c) == 401
