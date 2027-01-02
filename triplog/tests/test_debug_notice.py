"""While debug mode is on, administrators see a standing notice on every page of the administration."""
import pytest
import two_vehicles as tv


@pytest.fixture
def page(app_module, db, monkeypatch):
    import config
    tv.offline(monkeypatch)
    tv.fill(db)

    def get(user, url, on):
        monkeypatch.setattr(config, "ENABLE_DEBUG", on)
        r = tv.client(app_module, user).get(url, base_url=tv.BASE)
        assert r.status_code == 200
        return r.get_data(as_text=True)
    return get


@pytest.mark.parametrize("url", ["/admin", "/exports"])
def test_notice_only_for_administrators_while_debug_is_on(page, url):
    notice = '<div class="adm-debug" role="status">'
    html = page(tv.ADMIN, url, True)
    assert html.count(notice) == 1 and "ENABLE_DEBUG=0" in html
    assert notice not in page(tv.ADMIN, url, False)
    assert notice not in page(tv.DRIVER, url, True) and notice not in page(tv.FAMILY, url, True)
