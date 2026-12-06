"""
Tests for the web UI (web.py) and config_store.py.

Run with:
    pytest tests.py tests_web.py -v
"""

import re

import pytest
import yaml

import config_store
from web import create_app

AUTH = {"Authorization": "Basic YWRtaW46c2VjcmV0"}  # admin:secret


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        self.query = query

    def fetchall(self):
        if "geofences" in self.query:
            return self.rows["geofences"]
        if "FROM settings" in self.query:
            return self.rows.get("settings", [])
        return self.rows.get("recent", [])

    def close(self):
        pass


class FakeConn:
    def __init__(self, rows):
        self.rows = rows

    def cursor(self):
        return FakeCursor(self.rows)

    def close(self):
        pass


GEOFENCES = [(1, "Home", 49.1951, 16.6068, 50)]


@pytest.fixture
def app(tmp_path):
    path = tmp_path / "config.yaml"
    application = create_app(config_path=str(path), root_path="/private-charging",
                             password="secret", user="admin",
                             db_connector=lambda: FakeConn({"geofences": GEOFENCES}))
    application.config["TESTING"] = True
    application.config_path = path
    return application


@pytest.fixture
def client(app):
    return app.test_client()


def csrf(client, url="/private-charging/"):
    html = client.get(url, headers=AUTH).get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', html).group(1)


def location_form(token, **overrides):
    """Form with one price list "p0"; weekday_*/weekend_*/valid_from map to it."""
    form = {
        "csrf_token": token, "name": "Home", "lat": "49.1951", "lon": "16,6068",
        "radius_m": "100", "currency": "czk", "timezone": "", "period": ["p0"],
        "p0_valid_from": "2024-01-01",
        "p0_weekday_from": ["00:00", "06:00"], "p0_weekday_to": ["06:00", "24:00"],
        "p0_weekday_price": ["4", "7,5"], "p0_weekend_same": "on",
    }
    for key, value in overrides.items():
        if key.startswith(("weekday_", "weekend_", "valid_from")):
            key = "p0_" + key
        form[key] = value
    return form


class TestAuth:
    def test_login_required(self, client):
        assert client.get("/private-charging/").status_code == 401

    def test_wrong_password(self, client):
        assert client.get("/private-charging/",
                          headers={"Authorization": "Basic YWRtaW46d3Jvbmc="}).status_code == 401

    def test_health_is_public(self, client):
        assert client.get("/private-charging/health").status_code == 200

    def test_root_redirects_to_prefix(self, client):
        resp = client.get("/", headers=AUTH)
        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/private-charging/")

    def test_post_without_csrf_rejected(self, client):
        resp = client.post("/private-charging/location/new", data=location_form(""), headers=AUTH)
        assert resp.status_code == 400

    def test_no_password_shows_warning(self, tmp_path):
        app = create_app(config_path=str(tmp_path / "c.yaml"), root_path="/pc", password="")
        html = app.test_client().get("/pc/").get_data(as_text=True)
        assert "No password set" in html


class TestPages:
    @pytest.mark.parametrize("url", ["/", "/location/new", "/settings", "/sessions"])
    def test_pages_render(self, client, url):
        assert client.get("/private-charging" + url, headers=AUTH).status_code == 200

    def test_geofences_api(self, client):
        data = client.get("/private-charging/api/geofences", headers=AUTH).get_json()
        assert data["geofences"] == [
            {"id": 1, "name": "Home", "lat": 49.1951, "lon": 16.6068, "radius_m": 50}]

    def test_geofences_db_down(self, tmp_path):
        def broken():
            raise OSError("connection refused")
        app = create_app(config_path=str(tmp_path / "c.yaml"), root_path="/pc", password="",
                         db_connector=broken)
        resp = app.test_client().get("/pc/api/geofences")
        assert resp.status_code == 503
        assert resp.get_json()["geofences"] == []


class TestLocationEditing:
    def test_create_location(self, app, client):
        token = csrf(client)
        resp = client.post("/private-charging/location/new", data=location_form(token), headers=AUTH)
        assert resp.status_code == 302
        saved = yaml.safe_load(app.config_path.read_text())
        loc = saved["LOCATIONS"][0]
        assert loc["name"] == "Home"
        assert loc["lon"] == pytest.approx(16.6068)          # comma decimal accepted
        assert loc["currency"] == "CZK"                      # upper-cased
        assert "timezone" not in loc                         # empty → global default
        prices = loc["tariffs"][0]
        assert str(prices["valid_from"]) == "2024-01-01"
        assert prices["weekday"] == [
            {"from": "00:00", "to": "06:00", "price": 4.0},
            {"from": "06:00", "to": "24:00", "price": 7.5}]
        assert prices["weekend"] == prices["weekday"]  # "same as weekdays"

    def test_gap_is_rejected_and_not_saved(self, app, client):
        token = csrf(client)
        form = location_form(token, weekday_to=["05:00", "24:00"])
        resp = client.post("/private-charging/location/new", data=form, headers=AUTH)
        assert resp.status_code == 400
        assert "no tariff between 05:00 and 06:00" in resp.get_data(as_text=True)
        assert not app.config_path.exists()

    def test_invalid_price(self, client):
        token = csrf(client)
        form = location_form(token, weekday_price=["4", "abc"])
        resp = client.post("/private-charging/location/new", data=form, headers=AUTH)
        assert resp.status_code == 400
        assert "not a valid price" in resp.get_data(as_text=True)

    def test_edit_and_delete(self, app, client):
        token = csrf(client)
        client.post("/private-charging/location/new", data=location_form(token), headers=AUTH)
        client.post("/private-charging/location/0",
                    data=location_form(token, name="Cottage", weekend_same="",
                                       weekend_from=["00:00"], weekend_to=["24:00"],
                                       weekend_price=["3"]),
                    headers=AUTH)
        loc = yaml.safe_load(app.config_path.read_text())["LOCATIONS"][0]
        assert loc["name"] == "Cottage"
        assert loc["tariffs"][0]["weekend"] == [{"from": "00:00", "to": "24:00", "price": 3.0}]

        client.post("/private-charging/location/0/delete", data={"csrf_token": token}, headers=AUTH)
        assert yaml.safe_load(app.config_path.read_text())["LOCATIONS"] == []

    def test_several_price_lists(self, app, client):
        token = csrf(client)
        form = location_form(token, period=["n1", "p0"],
                             n1_valid_from="2025-07-01", n1_weekend_same="on",
                             n1_weekday_from=["00:00"], n1_weekday_to=["24:00"],
                             n1_weekday_price=["9"])
        assert client.post("/private-charging/location/new", data=form,
                           headers=AUTH).status_code == 302
        tariffs = yaml.safe_load(app.config_path.read_text())["LOCATIONS"][0]["tariffs"]
        assert [str(p["valid_from"]) for p in tariffs] == ["2024-01-01", "2025-07-01"]  # sorted
        assert tariffs[1]["weekend"] == [{"from": "00:00", "to": "24:00", "price": 9.0}]
        html = client.get("/private-charging/location/0", headers=AUTH).get_data(as_text=True)
        assert html.index('value="2025-07-01"') < html.index('value="2024-01-01"')  # newest first

    def test_duplicate_start_date_rejected(self, app, client):
        token = csrf(client)
        form = location_form(token, period=["n1", "p0"], n1_valid_from="2024-01-01",
                             n1_weekend_same="on", n1_weekday_from=["00:00"],
                             n1_weekday_to=["24:00"], n1_weekday_price=["9"])
        resp = client.post("/private-charging/location/new", data=form, headers=AUTH)
        assert resp.status_code == 400
        assert "two price lists start on 2024-01-01" in resp.get_data(as_text=True)
        assert not app.config_path.exists()

    def test_invalid_start_date(self, client):
        token = csrf(client)
        resp = client.post("/private-charging/location/new",
                           data=location_form(token, valid_from="1.7.2025"), headers=AUTH)
        assert resp.status_code == 400
        assert "Invalid start date" in resp.get_data(as_text=True)

    def test_unknown_location_404(self, client):
        assert client.get("/private-charging/location/5", headers=AUTH).status_code == 404


class TestSettings:
    def test_save_settings(self, app, client):
        token = csrf(client)
        resp = client.post("/private-charging/settings", headers=AUTH, data={
            "csrf_token": token, "base_currency": "chf", "timezone": "Europe/Zurich",
            "schedule_hours": "12"})
        assert resp.status_code == 302
        saved = yaml.safe_load(app.config_path.read_text())
        assert saved["BASE_CURRENCY"] == "CHF"
        assert saved["TIMEZONE"] == "Europe/Zurich"
        assert saved["SCHEDULE_HOURS"] == 12

    def test_unknown_timezone(self, client):
        token = csrf(client)
        resp = client.post("/private-charging/settings", headers=AUTH, data={
            "csrf_token": token, "base_currency": "CZK", "timezone": "Mars/Olympus",
            "schedule_hours": "6"})
        assert resp.status_code == 400
        assert "Unknown timezone" in resp.get_data(as_text=True)


class TestConfigStore:
    def test_missing_file_gives_defaults(self, tmp_path):
        cfg = config_store.load(str(tmp_path / "nope.yaml"))
        assert cfg["LOCATIONS"] == []
        assert cfg["TIMEZONE"]

    def test_round_trip_and_backup(self, tmp_path):
        path = tmp_path / "config.yaml"
        cfg = {"LOCATIONS": [{"tariffs": {}, "name": "a"}], "BASE_CURRENCY": "CZK"}
        config_store.save(str(path), cfg)
        config_store.save(str(path), {**cfg, "BASE_CURRENCY": "EUR"})
        assert config_store.load(str(path))["BASE_CURRENCY"] == "EUR"
        assert yaml.safe_load((tmp_path / "config.yaml.bak").read_text())["BASE_CURRENCY"] == "CZK"
        text = path.read_text()
        assert text.index("BASE_CURRENCY") < text.index("LOCATIONS")   # stable key order
        assert text.index("name: a") < text.index("tariffs")


def test_tariff_bar():
    from web import tariff_bar
    segs = tariff_bar([{"from": "00:00", "to": "06:00", "price": 4.0},
                       {"from": "06:00", "to": "24:00", "price": 7.5},
                       {"from": "bad", "to": "24:00", "price": 1}])
    assert [(s["left"], s["width"], s["level"]) for s in segs] == [(0, 25, 0), (25, 75, 4)]
    assert tariff_bar([{"from": "00:00", "to": "24:00", "price": 4}])[0]["level"] == 0


class TestRunner:
    def test_invalid_config_reports_error(self, tmp_path):
        from web import Runner
        result = Runner(str(tmp_path / "missing.yaml")).run()
        assert "Invalid configuration" in result["error"]

    def test_only_one_run_at_a_time(self, tmp_path):
        from web import Runner
        runner = Runner(str(tmp_path / "missing.yaml"))
        runner.lock.acquire()
        try:
            assert "in progress" in runner.run()["error"]
        finally:
            runner.lock.release()


# ─── Translations ─────────────────────────────────────────────────────────────

class TestLocaleMatching:
    @pytest.mark.parametrize("tag, expected", [
        ("cs", "cs"), ("cs-CZ", "cs"), ("de-AT", "de"), ("en-US", "en"),
        ("nb", "nb"), ("nn", "nb"), ("no", "nb"),
        ("zh", "zh_Hans"), ("zh-CN", "zh_Hans"), ("zh-Hans", "zh_Hans"),
        ("zh-TW", "zh_Hant"), ("zh-HK", "zh_Hant"), ("zh-Hant-TW", "zh_Hant"),
        ("zh_Hant", "zh_Hant"),
        ("ru", None), ("pl", None), ("", None), (None, None),
    ])
    def test_match(self, tag, expected):
        from i18n import match_locale
        assert match_locale(tag) == expected

    def test_order_query_session_browser_default(self):
        from i18n import select_locale
        session = {}
        assert select_locale(None, session, ["ru", "de"]) == "de"       # strict browser match
        assert select_locale(None, session, ["ru"]) == "en"             # default
        assert select_locale("fr", session, ["de"]) == "fr"             # query wins …
        assert session["locale"] == "fr"
        assert select_locale(None, session, ["de"]) == "fr"             # … and is remembered
        assert select_locale("xx", session, ["de"]) == "fr"             # invalid query ignored


class TestTranslatedPages:
    def test_browser_language(self, client):
        html = client.get("/private-charging/",
                          headers={**AUTH, "Accept-Language": "cs-CZ,cs;q=0.9"}).get_data(as_text=True)
        assert '<html lang="cs">' in html
        assert ">Místa<" in html and ">Nastavení<" in html

    def test_switcher_is_remembered(self, client):
        client.get("/private-charging/settings?locale=ja", headers=AUTH)
        html = client.get("/private-charging/",
                          headers={**AUTH, "Accept-Language": "de"}).get_data(as_text=True)
        assert ">場所<" in html

    def test_validation_message_translated(self, client):
        token = csrf(client)
        form = location_form(token, weekday_to=["05:00", "24:00"])
        resp = client.post("/private-charging/location/new", data=form,
                           headers={**AUTH, "Accept-Language": "de"})
        assert "kein Tarif zwischen 05:00 und 06:00" in resp.get_data(as_text=True)

    def test_unsupported_language_falls_back_to_english(self, client):
        html = client.get("/private-charging/",
                          headers={**AUTH, "Accept-Language": "ru"}).get_data(as_text=True)
        assert '<html lang="en">' in html and ">Locations<" in html


class TestCatalogs:
    """Every TeslaMate UI language has a complete, compiled catalog."""

    def _catalogs(self):
        import os

        from babel.messages.pofile import read_po

        from i18n import LANGUAGES
        base = os.path.join(os.path.dirname(__file__), "translations")
        pot = read_po(open(os.path.join(base, "messages.pot"), "rb"))
        for lang in LANGUAGES:
            if lang == "en":
                continue
            path = os.path.join(base, lang, "LC_MESSAGES")
            yield lang, pot, read_po(open(os.path.join(path, "messages.po"), "rb")), path

    def test_complete(self):
        import re
        ph = lambda s: sorted(re.findall(r"%\(\w+\)s", s))  # noqa: E731
        for lang, pot, po, _path in self._catalogs():
            ids = {m.id for m in pot if m.id}
            assert {m.id for m in po if m.id} == ids, lang
            for m in po:
                if m.id:
                    assert m.string, f"{lang}: untranslated {m.id!r}"
                    assert ph(m.string) == ph(m.id), f"{lang}: placeholders in {m.id!r}"

    def test_compiled_mo_is_up_to_date(self):
        import io
        import os

        from babel.messages.mofile import write_mo
        for lang, _pot, po, path in self._catalogs():
            buf = io.BytesIO()
            write_mo(buf, po)
            with open(os.path.join(path, "messages.mo"), "rb") as fh:
                assert fh.read() == buf.getvalue(), \
                    f"{lang}: run `pybabel compile -d translations`"

    def test_template_matches_source_texts(self, tmp_path):
        """messages.pot lists exactly the texts in the code and templates."""
        import os
        import subprocess
        import sys

        from babel.messages.pofile import read_po
        base = os.path.dirname(os.path.abspath(__file__))
        fresh = tmp_path / "messages.pot"
        subprocess.run([sys.executable, "-m", "babel.messages.frontend", "extract",
                        "-F", "babel.cfg", "--no-location", "-o", str(fresh), "."], capture_output=True,
                       cwd=base, check=True)
        ids = lambda path: {m.id for m in read_po(open(path, "rb")) if m.id}  # noqa: E731
        expected = ids(fresh)
        current = ids(os.path.join(base, "translations", "messages.pot"))
        assert current == expected, (
            f"new: {sorted(expected - current)}, removed: {sorted(current - expected)} — "
            "run `pybabel extract` and `pybabel update` (see README)")


# ─── Recalculation ────────────────────────────────────────────────────────────

class RecalcDB:
    """Fake TeslaMate DB for run_import: charging sessions + recorded UPDATEs."""

    def __init__(self, sessions):
        self.sessions = sessions
        self.updates = []
        self.queries = []

    def __call__(self):  # used as db_connector
        return self

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=()):
        self.queries.append((query, params))
        self._rows = []
        if query.lstrip().startswith("UPDATE"):
            self.updates.append(params)
        elif "FROM charging_processes" in query:
            self._rows = self.sessions
        elif "FROM geofences" in query:
            self._rows = GEOFENCES

    def fetchall(self):
        return self._rows

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


class TestRecalculation:
    from datetime import datetime as _dt
    SESSIONS = [
        # id, start (UTC), end, lat, lon, added, used, cost, fast (DC)
        (1, _dt(2024, 3, 1, 10), _dt(2024, 3, 1, 11), 49.1951, 16.6068, 10.0, 10.0, 99.0, False),
        (2, _dt(2024, 3, 2, 10), _dt(2024, 3, 2, 11), 50.0755, 14.4378, 5.0, 5.0, 12.0, False),  # elsewhere
    ]

    @pytest.fixture
    def setup(self, tmp_path):
        db = RecalcDB(self.SESSIONS)
        app = create_app(config_path=str(tmp_path / "config.yaml"), root_path="/pc",
                         password="", db_connector=db)
        client = app.test_client()
        token = csrf(client, "/pc/")
        assert client.post("/pc/location/new", data=location_form(token)).status_code == 302
        return client, token, db

    def recalc(self, client, token, mode):
        return client.post("/pc/run", data={
            "csrf_token": token, "mode": mode, "recalc_location": "Home",
            "recalc_from": "2024-03-01", "recalc_to": "2024-03-31"})

    def test_page_warns(self, setup):
        client, _token, _db = setup
        html = client.get("/pc/location/0/recalculate").get_data(as_text=True)
        assert "overwrites ALL costs" in html
        assert 'value="2024-01-01"' in html   # defaults to the oldest price list

    def test_preview_shows_old_and_new_without_writing(self, setup):
        client, token, db = setup
        html = self.recalc(client, token, "preview").get_data(as_text=True)
        assert "99.00" in html and "75.00" in html   # Fri 11:00 CET → 10 kWh × 7.5
        assert db.updates == []

    def test_overwrites_only_this_location(self, setup):
        client, token, db = setup
        self.recalc(client, token, "write")
        assert db.updates == [(75.0, 1)]
        query, params = next(q for q in db.queries if "FROM charging_processes" in q[0])
        assert "start_date >=" in query and "cost IS NULL" not in query
        # local (Europe/Prague) dates → naive UTC bounds
        assert params == (self._dt(2024, 2, 29, 23), self._dt(2024, 3, 31, 22))

    def test_invalid_dates(self, setup):
        client, token, _db = setup
        resp = client.post("/pc/run", data={"csrf_token": token, "mode": "preview",
                                            "recalc_location": "Home",
                                            "recalc_from": "2024-04-01", "recalc_to": "2024-03-01"})
        assert resp.status_code == 400


class TestFallback:
    from datetime import datetime as _dt
    SESSIONS = [
        # id, start (UTC), end, lat, lon, added, used, cost, fast (DC)
        (1, _dt(2024, 3, 1, 10), _dt(2024, 3, 1, 11), 49.1951, 16.6068, 10.0, 10.0, None, False),
        (2, _dt(2024, 3, 2, 10), _dt(2024, 3, 2, 11), 50.0755, 14.4378, 5.0, 6.0, None, False),
        (3, _dt(2024, 3, 3, 10), _dt(2024, 3, 3, 11), 49.4000, 15.2000, 40.0, 42.0, None, True),
        (4, _dt(2024, 2, 3, 10), _dt(2024, 2, 3, 11), 50.0755, 14.4378, 5.0, 5.0, None, False),
    ]

    @pytest.fixture
    def setup(self, tmp_path):
        db = RecalcDB(self.SESSIONS)
        app = create_app(config_path=str(tmp_path / "config.yaml"), root_path="/pc",
                         password="", db_connector=db)
        client = app.test_client()
        token = csrf(client, "/pc/")
        assert client.post("/pc/location/new", data=location_form(token)).status_code == 302
        return client, token, db, tmp_path / "config.yaml"

    def save(self, client, token, price, valid_from=""):
        return client.post("/pc/settings", data={
            "csrf_token": token, "base_currency": "CZK", "timezone": "Europe/Prague",
            "schedule_hours": "0", "fallback_price": price, "fallback_from": valid_from})

    def test_save_and_switch_off(self, setup):
        client, token, _db, path = setup
        assert self.save(client, token, "6,5", "2024-03-01").status_code == 302
        assert yaml.safe_load(path.read_text())["FALLBACK"] == {"price": 6.5, "valid_from": "2024-03-01"}
        html = client.get("/pc/").get_data(as_text=True)
        assert "6.5 CZK/kWh" in html and "2024-03-01" in html
        assert self.save(client, token, "").status_code == 302
        assert "FALLBACK" not in yaml.safe_load(path.read_text())

    def test_invalid_price(self, setup):
        client, token, _db, path = setup
        resp = self.save(client, token, "-3")
        assert resp.status_code == 400 and "≥ 0" in resp.get_data(as_text=True)
        assert "FALLBACK" not in yaml.safe_load(path.read_text())

    def test_run_prices_ac_elsewhere_but_not_dc(self, setup):
        client, token, db, _path = setup
        self.save(client, token, "6", "2024-03-01")
        html = client.post("/pc/run", data={"csrf_token": token, "mode": "write"}).get_data(as_text=True)
        assert "Elsewhere" in html
        # 1: at Home (Fri 11:00 CET, 7.5); 2: elsewhere 6 kWh × 6; 3: DC skipped; 4: before valid_from
        assert sorted(db.updates, key=lambda u: u[1]) == [(75.0, 1), (36.0, 2)]

    def test_recalculation_ignores_the_flat_rate(self, setup):
        client, token, db, _path = setup
        self.save(client, token, "6")
        client.post("/pc/run", data={"csrf_token": token, "mode": "write", "recalc_location": "Home",
                                     "recalc_from": "2024-01-01", "recalc_to": "2024-12-31"})
        assert db.updates == [(75.0, 1)]


class TestSavings:
    from datetime import datetime as _dt
    SESSIONS = [
        # Fri 2024-03-01 10:00–11:00 UTC = 11–12 CET, peak 7.5
        (1, _dt(2024, 3, 1, 10), _dt(2024, 3, 1, 11), 49.1951, 16.6068, 10.0, 10.0, 75.0, False),
        # Fri 2024-03-01 23:00 – Sat 01:00 UTC = 00–02 CET Sat, weekend (same as weekday) off-peak 4
        (2, _dt(2024, 3, 1, 23), _dt(2024, 3, 2, 1), 49.1951, 16.6068, 20.0, 20.0, 80.0, False),
        # April, at home, off-peak
        (3, _dt(2024, 4, 2, 1), _dt(2024, 4, 2, 3), 49.1951, 16.6068, 8.0, 8.0, None, False),
        # elsewhere, and DC at home: not counted
        (4, _dt(2024, 3, 2, 10), _dt(2024, 3, 2, 11), 50.0755, 14.4378, 5.0, 5.0, 12.0, False),
        (5, _dt(2024, 3, 3, 10), _dt(2024, 3, 3, 11), 49.1951, 16.6068, 30.0, 30.0, None, True),
    ]

    @pytest.fixture
    def client(self, tmp_path):
        db = RecalcDB(self.SESSIONS)
        app = create_app(config_path=str(tmp_path / "config.yaml"), root_path="/pc",
                         password="", db_connector=db)
        client = app.test_client()
        token = csrf(client, "/pc/")
        assert client.post("/pc/location/new", data=location_form(token)).status_code == 302
        return client

    def test_months_and_total(self, client):
        html = client.get("/pc/savings?location=Home&from=2024-03-01&to=2024-04-30").get_data(as_text=True)
        assert "2024-03" in html and "2024-04" in html
        # total: 38 kWh, cost 75 + 80 + 32 = 187, cheapest 38 × 4 = 152, 28 of 38 kWh cheap
        assert "74%" in html
        assert "152.00 CZK" in html and "187.00 CZK" in html and "35.00 CZK" in html

    def test_defaults_to_the_first_location_and_last_year(self, client):
        from datetime import date
        resp = client.get("/pc/savings")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "<option selected>Home</option>" in html
        assert f'name="to" value="{date.today().isoformat()}"' in html
        first = re.search(r'name="from" value="(\d{4}-\d{2}-\d{2})"', html).group(1)
        assert first.endswith("-01") and 330 <= (date.today() - date.fromisoformat(first)).days <= 366

    def test_without_locations(self, tmp_path):
        app = create_app(config_path=str(tmp_path / "config.yaml"), root_path="/pc", password="")
        html = app.test_client().get("/pc/savings").get_data(as_text=True)
        assert "No locations yet" in html

    def test_bad_input(self, client):
        assert client.get("/pc/savings?location=Nowhere").status_code == 404
        assert client.get("/pc/savings?from=2024-05-01&to=2024-04-01").status_code == 400
        assert client.get("/pc/savings?from=yesterday").status_code == 400


def test_unwritable_config_shows_error(tmp_path):
    import os
    folder = tmp_path / "data"
    folder.mkdir()
    app = create_app(config_path=str(folder / "config.yaml"), root_path="/pc", password="")
    client = app.test_client()
    token = csrf(client, "/pc/")
    os.chmod(folder, 0o500)          # like a ./data folder created by root
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("running as root, permissions are not enforced")
        resp = client.post("/pc/location/new", data=location_form(token))
    finally:
        os.chmod(folder, 0o700)
    assert resp.status_code == 400
    assert "Cannot save the configuration" in resp.get_data(as_text=True)


# ─── Links back to TeslaMate / Grafana ────────────────────────────────────────

class TestTeslaMateLinks:
    def _app(self, tmp_path, settings_rows=None, connector=None):
        calls = []

        def connect():
            calls.append(1)
            if connector:
                return connector()
            return FakeConn({"geofences": [], "settings": settings_rows or []})

        app = create_app(config_path=str(tmp_path / "c.yaml"), root_path="/pc", password="",
                         db_connector=connect)
        return app.test_client(), calls

    def test_links_from_teslamate_settings(self, tmp_path):
        client, _ = self._app(tmp_path, [("https://tm.example.com/", "https://tm.example.com/grafana")])
        html = client.get("/pc/").get_data(as_text=True)
        assert '<a class="navbar-item" href="https://tm.example.com">TeslaMate</a>' in html
        assert 'href="https://tm.example.com/grafana" target="_blank"' in html

    def test_unset_or_unsafe_urls_are_not_shown(self, tmp_path):
        client, _ = self._app(tmp_path, [(None, "javascript:alert(1)")])
        html = client.get("/pc/").get_data(as_text=True)
        assert ">TeslaMate</a>" not in html and "javascript:" not in html

    def test_database_down_page_still_works(self, tmp_path):
        def broken():
            raise OSError("connection refused")
        client, _ = self._app(tmp_path, connector=broken)
        resp = client.get("/pc/")
        assert resp.status_code == 200
        assert ">TeslaMate</a>" not in resp.get_data(as_text=True)

    def test_urls_are_cached(self, tmp_path):
        client, calls = self._app(tmp_path, [("https://tm.example.com", None)])
        client.get("/pc/")
        client.get("/pc/settings")
        assert len(calls) == 1


def test_safe_url():
    from web import safe_url
    assert safe_url(" http://192.168.1.5:4000/ ") == "http://192.168.1.5:4000"
    assert safe_url("ftp://x") is None
    assert safe_url('https://x" onclick="y') is None
    assert safe_url("") is None and safe_url(None) is None

