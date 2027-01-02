"""A small file can hold a huge picture, and a receipt text can be made of digits only: both are turned away before the
work starts."""
import io
import time

import pytest
import two_vehicles as tv
from PIL import Image


def _png(width, height):
    buf = io.BytesIO()
    Image.new("1", (width, height)).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def driver(app_module, db, monkeypatch):
    import beleg
    tv.offline(monkeypatch)
    tv.fill(db)
    monkeypatch.setattr(beleg, "ocr_verfuegbar", lambda: True)
    return tv.client(app_module, tv.DRIVER)


@pytest.mark.parametrize("url,field", [("/api/user/avatar", "avatar"), ("/api/charge/external/beleg", "file")])
def test_huge_picture_is_refused_before_it_is_decoded(driver, monkeypatch, url, field):
    decoded = []
    monkeypatch.setattr(Image.Image, "convert", lambda self, *a, **k: decoded.append(self.size))
    r = driver.post(url, base_url=tv.BASE, data={field: (io.BytesIO(_png(12000, 12000)), "b.png")},
                    content_type="multipart/form-data")
    assert r.status_code == 400 and r.get_json()["error"] and not decoded


def test_limit_leaves_room_for_photos_and_long_screenshots():
    from images import open_image
    for size in ((6000, 8000), (1290, 20000)):
        assert open_image(_png(*size)).size == size
    with pytest.raises(ValueError):
        open_image(_png(8000, 8000))


def test_receipt_text_is_limited(driver, monkeypatch):
    import beleg
    start = time.perf_counter()
    beleg.felder_aus_text("1" * 40_000)
    assert time.perf_counter() - start < 2
    lengths = []
    monkeypatch.setattr(beleg, "felder_aus_text", lambda text, *a: lengths.append(len(text)) or {})
    assert driver.post("/api/charge/external/beleg", base_url=tv.BASE, json={"text": "1 " * 500_000}).status_code == 200
    assert lengths == [beleg.MAX_TEXT]
