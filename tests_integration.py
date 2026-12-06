"""
Integration tests against a real TeslaMate database.

They need a PostgreSQL database migrated by the official TeslaMate image and
are skipped unless TESLAMATE_INTEGRATION=1.  CI starts TeslaMate with
ci/teslamate.yml; locally:

    docker compose -f ci/teslamate.yml up -d
    ci/wait-for-teslamate.sh
    TESLAMATE_INTEGRATION=1 DATABASE_HOST=localhost DATABASE_PASS=secret pytest tests_integration.py

The tests insert their own car, geo-fence and charges and remove them again.
"""

import os
from datetime import date

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("TESLAMATE_INTEGRATION") != "1",
                                reason="needs a TeslaMate database (TESLAMATE_INTEGRATION=1)")

VIN = "CITEST0000000001"
HOME = (49.195100, 16.606800)
ELSEWHERE = (50.075500, 14.437800)

CONFIG = {
    "BASE_CURRENCY": "CZK",          # same as the location → no FX lookups
    "TIMEZONE": "Europe/Prague",
    "LOCATIONS": [{
        "name": "CI Home", "lat": HOME[0], "lon": HOME[1], "radius_m": 50, "currency": "CZK",
        "tariffs": [{
            "valid_from": "2024-01-01",
            "weekday": [{"from": "00:00", "to": "06:00", "price": 4.0},
                        {"from": "06:00", "to": "24:00", "price": 7.5}],
            "weekend": [{"from": "00:00", "to": "24:00", "price": 4.0}],
        }],
    }],
}

# Columns this tool reads or writes — fails clearly if TeslaMate renames one.
USED_COLUMNS = {
    "charging_processes": {"id", "start_date", "end_date", "charge_energy_added",
                           "charge_energy_used", "cost", "position_id"},
    "positions": {"id", "latitude", "longitude"},
    "charges": {"date", "charge_energy_added", "charger_power", "charging_process_id"},
    "geofences": {"id", "name", "latitude", "longitude", "radius"},
    "settings": {"id", "base_url", "grafana_url"},
}


@pytest.fixture(scope="module")
def conn():
    from importer import db_connect, db_settings
    connection = db_connect(db_settings({}))
    yield connection
    connection.close()


@pytest.fixture
def charges(conn):
    """
    Three finished charges, all without a cost:
      scheduled  — Mon 2025-03-03, plugged in 18:00 CET, charging 00:00–02:00 (off-peak)
      evening    — Mon 2025-08-04 19:00–21:00 CEST (peak), no samples
      elsewhere  — outside the location, cost 99 (must stay untouched)
      away_ac    — outside the location, AC, no cost (flat rate only)
      away_dc    — outside the location, DC fast charger, no cost (never priced)
    """
    with conn.cursor() as cur:
        cur.execute("INSERT INTO car_settings DEFAULT VALUES RETURNING id")
        settings_id = cur.fetchone()[0]
        cur.execute("""INSERT INTO cars (eid, vid, vin, name, settings_id, inserted_at, updated_at)
                       VALUES (424242, 424242, %s, 'CI car', %s, now(), now()) RETURNING id""",
                    (VIN, settings_id))
        car_id = cur.fetchone()[0]
        cur.execute("""INSERT INTO geofences (name, latitude, longitude, radius, inserted_at, updated_at)
                       VALUES ('CI Home', %s, %s, 50, now(), now()) RETURNING id""", HOME)
        geofence_id = cur.fetchone()[0]

        def position(when, lat_lon):
            cur.execute("""INSERT INTO positions (car_id, date, latitude, longitude)
                           VALUES (%s, %s, %s, %s) RETURNING id""", (car_id, when, *lat_lon))
            return cur.fetchone()[0]

        def charge(start, end, added, used, pos, cost=None):
            cur.execute("""INSERT INTO charging_processes (car_id, position_id, start_date, end_date,
                                   charge_energy_added, charge_energy_used, cost)
                           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                        (car_id, pos, start, end, added, used, cost))
            return cur.fetchone()[0]

        ids = {
            "scheduled": charge("2025-03-03 17:00", "2025-03-04 01:00", 20, 22,
                                position("2025-03-03 17:00", HOME)),
            "evening": charge("2025-08-04 17:00", "2025-08-04 19:00", 10, 11,
                              position("2025-08-04 17:00", HOME)),
            "elsewhere": charge("2025-08-05 09:00", "2025-08-05 10:00", 10, 11,
                                position("2025-08-05 09:00", ELSEWHERE), cost=99),
            "away_ac": charge("2025-08-06 09:00", "2025-08-06 12:00", 10, 11,
                              position("2025-08-06 09:00", ELSEWHERE)),
            "away_dc": charge("2025-08-07 09:00", "2025-08-07 09:30", 40, 42,
                              position("2025-08-07 09:00", ELSEWHERE)),
        }
        cur.execute("""INSERT INTO charges (charging_process_id, date, charge_energy_added, charger_power,
                               ideal_battery_range_km, fast_charger_present, fast_charger_brand)
                       VALUES (%s, '2025-08-07 09:10', 15, 120, 300, true, 'Tesla')""", (ids["away_dc"],))
        for when, added, power in [("2025-03-03 17:00", 0, 0), ("2025-03-03 23:00", 0, 0),
                                   ("2025-03-04 00:00", 10, 11), ("2025-03-04 01:00", 20, 11)]:
            cur.execute("""INSERT INTO charges (charging_process_id, date, charge_energy_added,
                                   charger_power, ideal_battery_range_km)
                           VALUES (%s, %s, %s, %s, 300)""", (ids["scheduled"], when, added, power))
    conn.commit()

    yield ids

    with conn.cursor() as cur:
        cur.execute("DELETE FROM charges WHERE charging_process_id = ANY(%s)", (list(ids.values()),))
        cur.execute("DELETE FROM charging_processes WHERE car_id = %s", (car_id,))
        cur.execute("DELETE FROM positions WHERE car_id = %s", (car_id,))
        cur.execute("DELETE FROM cars WHERE id = %s", (car_id,))
        cur.execute("DELETE FROM car_settings WHERE id = %s", (settings_id,))
        cur.execute("DELETE FROM geofences WHERE id = %s", (geofence_id,))
    conn.commit()


def costs(conn, ids):
    with conn.cursor() as cur:
        cur.execute("SELECT id, cost FROM charging_processes WHERE id = ANY(%s)", (list(ids.values()),))
        by_id = {i: (None if c is None else float(c)) for i, c in cur.fetchall()}
    return {name: by_id[i] for name, i in ids.items()}


def test_teslamate_schema_has_the_columns_we_use(conn):
    with conn.cursor() as cur:
        for table, columns in USED_COLUMNS.items():
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s",
                        (table,))
            present = {row[0] for row in cur.fetchall()}
            assert columns <= present, f"{table}: missing {sorted(columns - present)}"


def test_import_prices_charges(conn, charges):
    from importer import prepare_config, run_import
    summary = run_import(prepare_config(CONFIG), conn=conn)
    assert summary["errors"] == 0
    assert costs(conn, charges) == {
        "scheduled": 88.0,    # 22 kWh from the grid × 4.0 — charged at night
        "evening": 82.5,      # 11 kWh × 7.5 peak
        "elsewhere": 99.0,    # not at the location: untouched
        "away_ac": None,      # no flat rate configured
        "away_dc": None,
    }


def test_flat_rate_prices_ac_elsewhere_but_never_dc(conn, charges):
    from importer import prepare_config, run_import
    config = {**CONFIG, "FALLBACK": {"price": 6, "valid_from": "2025-08-01"}}
    run_import(prepare_config(config), conn=conn)
    got = costs(conn, charges)
    assert got["away_ac"] == 66.0       # 11 kWh × 6
    assert got["away_dc"] is None       # Supercharger: cost comes from the operator
    assert got["elsewhere"] == 99.0


def test_dry_run_writes_nothing(conn, charges):
    from importer import prepare_config, run_import
    summary = run_import(prepare_config(CONFIG), dry_run=True, conn=conn)
    assert {s["id"] for s in summary["sessions"]} >= {charges["scheduled"], charges["evening"]}
    assert costs(conn, charges)["scheduled"] is None


def test_recalculation_overwrites_only_the_location(conn, charges):
    from importer import prepare_config, run_import
    with conn.cursor() as cur:
        cur.execute("UPDATE charging_processes SET cost = 1 WHERE id = %s", (charges["evening"],))
    conn.commit()
    run_import(prepare_config(CONFIG), conn=conn, recalculate={
        "location": "CI Home", "date_from": date(2025, 1, 1), "date_to": date(2025, 12, 31)})
    assert costs(conn, charges) == {"scheduled": 88.0, "evening": 82.5, "elsewhere": 99.0,
                                    "away_ac": None, "away_dc": None}


def test_savings_analysis(conn, charges):
    from importer import analyze_savings, prepare_config
    result = analyze_savings(prepare_config(CONFIG), "CI Home", date(2025, 1, 1), date(2025, 12, 31), conn)
    months = {m["month"]: m for m in result["months"]}
    assert sorted(months) == ["2025-03", "2025-08"]          # charges elsewhere are not counted
    assert months["2025-03"]["cheap_kwh"] == pytest.approx(22)   # scheduled: all off-peak
    assert months["2025-08"]["cheap_kwh"] == pytest.approx(0)    # evening: all peak
    assert result["total"]["cost"] == pytest.approx(88.0 + 82.5)
    assert result["total"]["cheapest_cost"] == pytest.approx(33 * 4.0)


def grafana_sql(sql, car_ids):
    """Expand the Grafana macros and variables used by the dashboard."""
    import re
    sql = re.sub(r"\$__timeFilter\(([\w.]+)\)", r"\1 BETWEEN '2000-01-01' AND '2100-01-01'", sql)
    return sql.replace("$car_id", ",".join(map(str, car_ids))).replace("$utc_offset", "1")


def test_grafana_dashboard_queries(conn, charges):
    import json

    from importer import prepare_config, run_import
    run_import(prepare_config(CONFIG), conn=conn)
    with conn.cursor() as cur:
        cur.execute("""UPDATE charging_processes SET geofence_id = (SELECT id FROM geofences
                       WHERE name = 'CI Home') WHERE id = ANY(%s)""",
                    ([charges["scheduled"], charges["evening"]],))
        cur.execute("SELECT car_id FROM charging_processes WHERE id = %s", (charges["scheduled"],))
        car_ids = [cur.fetchone()[0]]
    conn.commit()

    with open(os.path.join(os.path.dirname(__file__), "grafana", "charging-costs.json")) as f:
        dashboard = json.load(f)
    results = {}
    with conn.cursor() as cur:
        for panel in dashboard["panels"]:
            for target in panel["targets"]:
                cur.execute(grafana_sql(target["rawSql"], car_ids))
                results[panel["title"]] = cur.fetchall()

    assert results["Cost"] == [(pytest.approx(88.0 + 82.5 + 99.0),)]
    by_place = {place: float(cost) for place, cost in results["Cost by place ($currency)"]}
    assert by_place["CI Home"] == pytest.approx(170.5)
    hours = dict(results["Energy by hour of day (kWh, UTC offset: $utc_offset h)"])
    assert len(hours) == 24 and float(hours["01"]) == pytest.approx(10)   # 00:00–01:00 UTC → 01 CET
    assert results["Charges"] == [(3,)]
    assert results["No cost"] == [(2,)]                     # away_ac, away_dc
    places = {row[2] for row in results["Charging sessions"]}
    assert len(results["Charging sessions"]) == 5 and {"CI Home", "DC"} <= places


def test_web_interface_reads_teslamate(tmp_path, conn, charges):
    from importer import db_connect, db_settings
    from web import create_app
    with conn.cursor() as cur:
        cur.execute("UPDATE settings SET base_url = 'https://tm.example.com', "
                    "grafana_url = 'https://tm.example.com/grafana'")
    conn.commit()

    app = create_app(config_path=str(tmp_path / "config.yaml"), root_path="/pc", password="",
                     db_connector=lambda: db_connect(db_settings({})))
    client = app.test_client()

    names = [g["name"] for g in client.get("/pc/api/geofences").get_json()["geofences"]]
    assert "CI Home" in names

    html = client.get("/pc/").get_data(as_text=True)
    assert 'href="https://tm.example.com">TeslaMate</a>' in html

    html = client.get("/pc/sessions").get_data(as_text=True)
    assert "<td>DC</td>" in html     # fast_charger_present is read from charges
