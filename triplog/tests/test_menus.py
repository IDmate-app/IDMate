"""One place for everything: the profile menu, the analysis tabs and the menu of the administration."""

import re

import pytest


@pytest.fixture
def get(app_module, db):
    db.execute("INSERT INTO vehicles (id, plate, device, name) VALUES (1, 'EV1', 'd1', 'Eins')")
    for uid, admin in ((1, 1), (2, 0)):
        db.execute("INSERT INTO users (id, username, password_hash, is_admin, active_vehicle_id) VALUES (?, ?, 'x', ?, 1)", (uid, f"u{uid}", admin))
    db.execute("INSERT INTO user_vehicle_access (user_id, vehicle_id) VALUES (2, 1)")
    db.commit()
    app_module.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def go(uid, url):
        with app_module.app.test_client() as c:
            with c.session_transaction() as s:
                s["_user_id"] = str(uid)
            return c.get(url).get_data(as_text=True)
    return go


def _entries(html):
    return re.findall(r'<option value="([a-z]+)"', html[html.index('id="admPick"'):html.index("</select>", html.index('id="admPick"'))])


def test_profile_menu_has_only_profile_administration_and_logout(get):
    html = get(1, "/trips")
    menu = html[html.index('class="profile-dropdown"'):]
    assert re.findall(r'<a href="(/[^"]*)" class="profile-opt', menu) == ["/profile", "/admin"]
    assert '<form method="post" action="/logout">' in menu and 'name="csrf_token"' in menu
    assert 'type="submit" class="profile-opt btn-opt logout divider"' in menu


def test_every_analysis_page_shows_the_same_tabs(get):
    for url in ("/analysis", "/power", "/compare"):
        html = get(1, url)
        row = html[html.index('<nav class="sub-tabs"'):]
        row = row[:row.index("</nav>")]
        assert len(re.findall(r'class="sub-tab[ "]', row)) == 5 and row.count("sub-tab active") == 1, url
    assert 'href="/power"' not in get(2, "/analysis")


def test_every_menu_entry_has_its_panel_and_every_panel_an_entry(get):
    html = get(1, "/admin")
    panels = set(re.findall(r'class="tab-content[^"]*" id="tab-([a-z]+)"', html))
    assert set(_entries(html)) == (panels | {"exports"}) - {"routes"} and 'id="tabbtn-routes"' not in html
    assert _entries(get(1, "/exports")) == _entries(html)
    assert _entries(get(2, "/admin")) == _entries(get(2, "/exports")) == ["tripbook", "geofencing", "exports"]
