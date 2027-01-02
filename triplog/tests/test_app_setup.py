"""First-run setup: open until the first account exists, closed afterwards."""
import pytest

NEW = {"username": "second", "password": "Second-Test-22", "password_confirm": "Second-Test-22", "language": "DE"}


@pytest.fixture
def client(app_module, db):
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    before = app_module._setup_required
    with app_module.app.test_client() as c:
        yield c
    app_module._setup_required = before


def _users(db):
    return [(r["username"], r["is_admin"]) for r in db.execute("SELECT username, is_admin FROM users ORDER BY id")]


def _add_owner(db):
    db.execute("INSERT INTO users (username, password_hash, is_admin) VALUES ('owner', 'x', 1)")
    db.commit()


def test_first_run_creates_the_admin(client, app_module, db):
    app_module._setup_required = True
    r = client.post("/setup", data={**NEW, "username": "owner"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/setup/2fa")
    assert _users(db) == [("owner", 1)]
    assert app_module.is_setup_required() is False


def test_post_is_closed_once_an_account_exists(client, app_module, db):
    _add_owner(db)
    app_module._setup_required = False
    r = client.post("/setup", data=NEW)
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    assert _users(db) == [("owner", 1)]
    assert client.get("/admin").status_code == 302


def test_a_stale_flag_does_not_create_a_second_admin(client, app_module, db):
    """Two setup requests at the same moment: the flag is still set, the account is there."""
    _add_owner(db)
    app_module._setup_required = True
    r = client.post("/setup", data=NEW)
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    assert _users(db) == [("owner", 1)]
    assert app_module.is_setup_required() is False
