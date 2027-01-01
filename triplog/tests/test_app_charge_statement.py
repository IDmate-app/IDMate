"""The editor of the charging statement (/charges/statement) and the document it
loads (/charges/print): same figures, no controls in the document, texts with
placeholders, and a month or a user the page must cope with."""

import json
import re

import pytest

from tests.test_app_charge_billing import client  # noqa: F401  (the same two cars and charges)


@pytest.fixture
def cs(app_module):
    from blueprints import charge_statement
    return charge_statement


def _get(c, path, **q):
    r = c.get(path, query_string={"year": "2027", "month": "01", **q})
    assert r.status_code == 200
    return r.get_data(as_text=True), r


def _st(html):
    return json.loads(re.search(r"window\.ST = (\{.*?\});</script>", html, re.S).group(1))


def test_the_bill_is_in_the_editor_and_not_in_the_document(client):
    edit, _ = _get(client, "/charges/statement")
    doc, _ = _get(client, "/charges/print")
    assert 'id="billAmount"' in edit and 'id="stParts"' in edit and "9,61&nbsp;€" in edit
    for control in ("billAmount", "<select", "<button", "contenteditable", "Stromrechnung Januar"):
        assert control not in doc
    assert "<b>9,61 €</b>" in doc and "<b>30,03 kWh</b>" in doc and "30,03 kWh" in edit


def test_only_the_document_may_be_framed_and_only_by_the_app(client):
    assert "frame-ancestors 'self'" in _get(client, "/charges/print")[1].headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in _get(client, "/charges/statement")[1].headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in client.get("/charges").headers["Content-Security-Policy"]


def test_every_text_of_the_editor_has_its_place_in_the_document(client, cs):
    edit, _ = _get(client, "/charges/statement")
    doc, _ = _get(client, "/charges/print", infos="1")
    ids = re.findall(r'<textarea id="(\w+)"', edit)
    assert sorted(ids) == sorted(cs.TEXTS["DE"]) and all(f'id="{i}"' in doc for i in ids)
    assert cs.TEXTS["DE"].keys() == cs.TEXTS["EN"].keys()


def test_placeholders_stay_in_the_editor_and_are_filled_in_the_document(client, cs):
    client.post("/api/settings", json={"invoice_intro": "Abrechnung {month} {year}<br>{kwh} kWh & <b>mehr</b>",
                                       "invoice_sender": "Firma {month}"})
    edit, _ = _get(client, "/charges/statement")
    assert "Abrechnung {month} {year}\n{kwh} kWh &amp; &lt;b&gt;mehr&lt;/b&gt;</textarea>" in edit
    doc, _ = _get(client, "/charges/print")
    assert "Abrechnung Januar 2027<br>30,03 kWh &amp; &lt;b&gt;mehr&lt;/b&gt;</div>" in doc and "Firma {month}" in doc
    v = _st(edit)["variables"]
    assert v["{month}"] == "Januar" and v["{date_to}"] == "31.01.2027" and v["{cost}"] == "9,61"
    # without saved texts the period is filled in as well
    client.post("/api/settings", json={"invoice_intro": cs.TEXTS["DE"]["invoice_intro"]})
    assert "vom 01.01.2027 bis zum 31.01.2027." in _get(client, "/charges/print")[0]


def test_the_pdf_is_named_like_the_document(client):
    name = _st(_get(client, "/charges/statement")[0])["file"]
    assert f"<title>{name[:-4]}</title>" in _get(client, "/charges/print")[0] and name.endswith(" 01-Januar EV1.pdf")


def test_note_about_the_other_car_can_be_left_out(client, db):
    db.execute("UPDATE charge_sessions SET start_time = '2027-01-25T01:00:00', end_time = '2027-01-25T02:00:00' WHERE id = 6")
    db.commit()
    assert 'name="excluded"' in _get(client, "/charges/statement")[0]
    assert "betreffen ein anderes Fahrzeug" in _get(client, "/charges/print")[0]
    assert "betreffen ein anderes Fahrzeug" not in _get(client, "/charges/print", excluded="0")[0]


def test_charges_on_the_road_are_listed_but_not_billed(client):
    edit, _ = _get(client, "/charges/statement")
    home, road = edit.split('id="stExt"')[0], edit.split('id="stExt"')[1].split("</details>")[0]
    assert "20.01." not in home and "20.01." in road and "23,60" in road and "59,0" in road


@pytest.mark.parametrize("q", [{"year": "", "month": ""}, {"month": "13"}, {"year": "abc"}, {"month": "0"}])
def test_an_impossible_month_shows_the_current_one(client, q):
    html, _ = _get(client, "/charges/statement", **q)
    from datetime import datetime
    n = datetime.now()
    assert (_st(html)["year"], _st(html)["month"]) == (str(n.year), f"{n.month:02d}") and "Monat läuft noch" in html


def test_month_links_cross_the_year(client):
    html, _ = _get(client, "/charges/statement", year="2026", month="12")
    assert "year=2026&amp;month=11" in html
    assert "year=2025&amp;month=12" in _get(client, "/charges/statement", year="2026", month="1")[0]


def test_a_user_without_rights_sees_figures_but_cannot_change_them(client):
    with client.session_transaction() as s:
        s["_user_id"] = "2"
    html, _ = _get(client, "/charges/statement")
    assert "9,61&nbsp;€" in html and 'id="stBillForm"' not in html and 'id="stSave"' not in html
    assert html.count('data-method=') == 2 and len(re.findall(r'data-method="\w+" aria-pressed="\w+" disabled', html)) == 2


def test_without_a_vehicle_the_page_says_so(client, db):
    db.execute("DELETE FROM user_vehicle_access")
    db.execute("DELETE FROM vehicles")
    db.commit()
    html, _ = _get(client, "/charges/statement")
    assert "Kein Fahrzeug angelegt." in html and "statement.js" not in html


# ── The document ────────────────────────────────────────────

def test_every_sheet_but_the_first_begins_a_page(client):
    doc, _ = _get(client, "/charges/print", readings="1", stats="1", ext_stats="1", infos="1")
    sheets = re.findall(r'<section class="(sheet[^"]*)">', doc)
    assert sheets[0] == "sheet" and len(sheets) == 6 and all("page-break-before" in s for s in sheets[1:])
    assert doc.count('<div class="sheet-hdr">') == 6
    # the page line of the PDF is filled in by statement-doc.js
    assert re.search(r'data-made="Erstellt mit IDmate [\d.]+ · github.com/[^"]+" data-page="EV1 · Januar 2027 · Seite \{0\} von \{1\}"', doc)


def test_font_and_scripts_of_the_document_are_served(client):
    doc, r = _get(client, "/charges/print", stats="1")
    font = re.search(r"url\('(/static/vendor/[\w.-]+)'\)", doc).group(1)
    assert client.get(font).get_data()[:4] == b"wOF2" and "font-src 'self'" in r.headers["Content-Security-Policy"]
    assert "window.statementPdf" in client.get("/static/statement-doc.js").get_data(as_text=True)


def test_the_printed_calculation_is_right_as_printed(app_module, cs):
    def shown(price, kwh, total, method="flat", mixed=False):
        with app_module.app.test_request_context():
            return cs._price_shown({"missing_bill": False, "price": price, "total": total, "method": method,
                                    "mixed_rates": mixed}, kwh)
    assert shown(.34, 158.28, 53.8152) == {"text": "34,0", "exact": True}
    # a bill: as many decimals as the amount needs, 158,28 x 35,24 would be 55,78
    assert shown(180.55 / 512.4, 158.28, 55.77, "actual") == {"text": "35,236", "exact": True}
    # amounts kept from before that no price explains: about, not equal
    assert shown(.34, 100, 30.0) == {"text": "34,0", "exact": False}


def test_price_in_cents_keeps_the_decimals_it_has(app_module, cs):
    with app_module.app.test_request_context():
        assert [cs._ct(r) for r in (.34, .2845, .32005, .3)] == ["34,0", "28,45", "32,005", "30,0"]
        assert cs._ct(.34, 0) == "34" and cs._ct(.285, 0) == "28,5"


def test_shades_of_the_month_table(cs):
    assert cs._heat([10, None, 20, 15]) == [0, 0, 4, 2]
    assert cs._heat([None, None]) == [0, 0] and cs._heat([7, 7]) == [0, 0] and cs._heat([]) == []


def test_the_document_follows_the_language(client, db):
    db.execute("UPDATE users SET language = 'EN'")
    db.commit()
    doc, _ = _get(client, "/charges/print", stats="1")
    assert "Amount to reimburse" in doc and "January 2027" in doc and "<b>9.61 €</b>" in doc and "Januar 2027" not in doc
