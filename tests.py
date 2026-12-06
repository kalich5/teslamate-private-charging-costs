"""
Unit tests for teslamate-private-charging-costs.

Run with:
    pip install pytest
    pytest tests.py -v
"""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from geo import distance_m, find_location
from pricing import TariffGapError, calculate_cost, energy_profile, find_tariff, parse_time, validate_location

# ─── geo.py ───────────────────────────────────────────────────────────────────

class TestDistanceM:
    def test_same_point(self):
        assert distance_m(49.0, 16.0, 49.0, 16.0) == pytest.approx(0.0)

    def test_known_distance(self):
        # Prague → Brno ≈ 185 km
        dist = distance_m(50.0755, 14.4378, 49.1951, 16.6068)
        assert 180_000 < dist < 190_000

    def test_symmetry(self):
        d1 = distance_m(49.0, 16.0, 50.0, 17.0)
        d2 = distance_m(50.0, 17.0, 49.0, 16.0)
        assert d1 == pytest.approx(d2)


class TestFindLocation:
    LOCATIONS = [
        {"name": "home", "lat": 49.1951, "lon": 16.6068, "radius_m": 150,
         "currency": "CZK", "tariffs": {}},
    ]

    def test_match_inside_radius(self):
        # Same coordinates → distance 0
        loc = find_location(49.1951, 16.6068, self.LOCATIONS)
        assert loc is not None
        assert loc["name"] == "home"

    def test_no_match_outside_radius(self):
        # Prague coordinates → far from home
        loc = find_location(50.0755, 14.4378, self.LOCATIONS)
        assert loc is None

    def test_decimal_coordinates(self):
        # psycopg2 returns TeslaMate numeric columns as Decimal
        loc = find_location(Decimal("49.195100"), Decimal("16.606800"), self.LOCATIONS)
        assert loc is not None

    def test_missing_coordinates(self):
        assert find_location(None, None, self.LOCATIONS) is None
        assert find_location(49.1951, None, self.LOCATIONS) is None


# ─── pricing.py ───────────────────────────────────────────────────────────────

class TestParseTime:
    def test_normal_time(self):
        assert parse_time("06:00") == 360
        assert parse_time("00:00") == 0

    def test_midnight_end(self):
        assert parse_time("24:00") == 1440

    def test_invalid(self):
        with pytest.raises(ValueError):
            parse_time("25:00")


WEEKDAY_TARIFFS = [
    {"from": "00:00", "to": "06:00", "price": 4.0},
    {"from": "06:00", "to": "12:00", "price": 7.5},
    {"from": "12:00", "to": "15:00", "price": 4.0},
    {"from": "15:00", "to": "24:00", "price": 7.5},
]

FLAT_TARIFFS = [
    {"from": "00:00", "to": "24:00", "price": 5.0},
]

def prices(weekday, weekend, valid_from="2020-01-01"):
    """One price list (tariffs is a list of price lists)."""
    return [{"valid_from": valid_from, "weekday": weekday, "weekend": weekend}]


LOCATION = {
    "name": "home",
    "lat": 49.1951,
    "lon": 16.6068,
    "radius_m": 150,
    "currency": "CZK",
    "timezone": "UTC",
    "tariffs": prices(WEEKDAY_TARIFFS, [{"from": "00:00", "to": "24:00", "price": 4.0}]),
}


class TestFindTariff:
    def test_finds_correct_block(self):
        from datetime import time
        t = time(3, 30)
        block = find_tariff(WEEKDAY_TARIFFS, t)
        assert block is not None
        assert block["price"] == 4.0

    def test_finds_high_tariff(self):
        from datetime import time
        block = find_tariff(WEEKDAY_TARIFFS, time(9, 0))
        assert block["price"] == 7.5

    def test_boundary_belongs_to_next_block(self):
        from datetime import time
        assert find_tariff(WEEKDAY_TARIFFS, time(6, 0))["price"] == 7.5
        assert find_tariff(WEEKDAY_TARIFFS, time(5, 59, 59))["price"] == 4.0
        assert find_tariff(WEEKDAY_TARIFFS, time(23, 59, 59))["price"] == 7.5

    def test_no_match_returns_none(self):
        # Empty block list → always None
        assert find_tariff([], __import__("datetime").time(12, 0)) is None


class TestCalculateCost:
    def _utc(self, year, month, day, hour, minute):
        return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)

    def test_flat_rate_1kwh_1hour(self):
        """1 kWh over 1 hour at flat 5.0 → cost ≈ 5.0"""
        loc = {**LOCATION, "tariffs": prices(FLAT_TARIFFS, FLAT_TARIFFS)}
        # 2026-04-13 is a Monday
        start = self._utc(2026, 4, 13, 10, 0)
        end = self._utc(2026, 4, 13, 11, 0)
        cost = calculate_cost(start, end, 1.0, loc)
        assert cost == pytest.approx(5.0, rel=1e-3)

    def test_decimal_kwh(self):
        loc = {**LOCATION, "tariffs": prices(FLAT_TARIFFS, FLAT_TARIFFS)}
        start = self._utc(2026, 4, 13, 10, 0)
        end = self._utc(2026, 4, 13, 11, 0)
        assert calculate_cost(start, end, Decimal("1.00"), loc) == pytest.approx(5.0, rel=1e-3)

    def test_zero_duration(self):
        start = end = self._utc(2026, 4, 13, 10, 0)
        assert calculate_cost(start, end, 1.0, LOCATION) == 0.0

    def test_weekend_rate(self):
        """Saturday charging should use weekend rate (4.0 CZK/kWh)."""
        # 2026-04-11 is a Saturday
        start = self._utc(2026, 4, 11, 10, 0)
        end = self._utc(2026, 4, 11, 11, 0)
        cost = calculate_cost(start, end, 1.0, LOCATION)
        assert cost == pytest.approx(4.0, rel=1e-3)

    def test_mixed_tariff(self):
        """Session spanning NT→VT boundary should use blended rate."""
        # Monday 05:00–07:00: first hour at 4.0, second at 7.5 → avg 5.75
        start = self._utc(2026, 4, 13, 5, 0)
        end = self._utc(2026, 4, 13, 7, 0)
        cost = calculate_cost(start, end, 2.0, LOCATION)
        # 1 kWh * 4.0 + 1 kWh * 7.5 = 11.5
        assert cost == pytest.approx(11.5, rel=1e-9)

    def test_partial_last_minute_not_overcounted(self):
        """30 s session with 1 kWh at flat 5.0 must cost 5.0, not 10.0."""
        loc = {**LOCATION, "tariffs": prices(FLAT_TARIFFS, FLAT_TARIFFS)}
        start = self._utc(2026, 4, 13, 10, 0)
        end = start.replace(second=30)
        assert calculate_cost(start, end, 1.0, loc) == pytest.approx(5.0, rel=1e-9)

    def test_unaligned_start_and_end(self):
        """Seconds offsets on both ends are priced exactly across a tariff boundary."""
        # Monday 05:59:30–06:00:30 UTC: half at 4.0, half at 7.5 → 2 kWh → 11.5
        start = datetime(2026, 4, 13, 5, 59, 30, tzinfo=timezone.utc)
        end = datetime(2026, 4, 13, 6, 0, 30, tzinfo=timezone.utc)
        assert calculate_cost(start, end, 2.0, LOCATION) == pytest.approx(11.5, rel=1e-9)

    def test_tariff_uses_local_time_winter(self):
        """06:30–07:30 CET is VT (7.5) even though it is 05:30–06:30 UTC."""
        loc = {**LOCATION, "timezone": "Europe/Prague"}
        start = self._utc(2026, 1, 12, 5, 30)  # Monday
        end = self._utc(2026, 1, 12, 6, 30)
        assert calculate_cost(start, end, 1.0, loc) == pytest.approx(7.5, rel=1e-3)

    def test_tariff_uses_local_time_summer(self):
        """04:30–05:30 UTC in summer is 06:30–07:30 CEST → VT."""
        loc = {**LOCATION, "timezone": "Europe/Prague"}
        start = self._utc(2026, 7, 13, 4, 30)  # Monday
        end = self._utc(2026, 7, 13, 5, 30)
        assert calculate_cost(start, end, 1.0, loc) == pytest.approx(7.5, rel=1e-3)

    def test_weekend_boundary_uses_local_time(self):
        """Sunday 23:30 UTC is already Monday 00:30 CET → weekday NT 4.0, not weekend."""
        loc = {**LOCATION, "timezone": "Europe/Prague",
               "tariffs": prices(FLAT_TARIFFS, [{"from": "00:00", "to": "24:00", "price": 1.0}])}
        start = self._utc(2026, 1, 11, 23, 30)  # Sunday UTC
        end = self._utc(2026, 1, 12, 0, 30)
        assert calculate_cost(start, end, 1.0, loc) == pytest.approx(5.0, rel=1e-3)

    def test_missing_timezone_raises(self):
        loc = {k: v for k, v in LOCATION.items() if k != "timezone"}
        with pytest.raises(ValueError):
            calculate_cost(self._utc(2026, 1, 12, 5, 0), self._utc(2026, 1, 12, 6, 0), 1.0, loc)
    def test_gap_raises_instead_of_pricing_zero(self):
        gap = [{"from": "00:00", "to": "06:00", "price": 4.0},
               {"from": "07:00", "to": "24:00", "price": 7.5}]
        loc = {**LOCATION, "tariffs": prices(gap, gap)}
        with pytest.raises(TariffGapError):
            calculate_cost(self._utc(2026, 4, 13, 5, 0), self._utc(2026, 4, 13, 8, 0), 1.0, loc)


class TestCostBreakdown:
    """WEEKDAY_TARIFFS: 4.0 (00–06, 12–15) / 7.5 (06–12, 15–24); weekend 4.0 all day."""

    def utc(self, *args):
        return datetime(*args, tzinfo=timezone.utc)

    def test_charging_in_cheapest_block(self):
        from pricing import cost_breakdown
        # Monday 2026-04-13, 01:00–03:00: all at 4.0
        b = cost_breakdown([(self.utc(2026, 4, 13, 1), self.utc(2026, 4, 13, 3), 10)], LOCATION)
        assert b == pytest.approx({"cost": 40.0, "kwh": 10.0, "cheapest_cost": 40.0, "cheap_kwh": 10.0})

    def test_charging_across_peak_and_off_peak(self):
        from pricing import cost_breakdown
        # Monday 05:00–07:00: 5 kWh at 4.0 + 5 kWh at 7.5
        b = cost_breakdown([(self.utc(2026, 4, 13, 5), self.utc(2026, 4, 13, 7), 10)], LOCATION)
        assert b == pytest.approx({"cost": 57.5, "kwh": 10.0, "cheapest_cost": 40.0, "cheap_kwh": 5.0})

    def test_weekend_uses_its_own_cheapest_price(self):
        from pricing import cost_breakdown
        weekend = [{"from": "00:00", "to": "12:00", "price": 3.0},
                   {"from": "12:00", "to": "24:00", "price": 5.0}]
        loc = {**LOCATION, "tariffs": prices(WEEKDAY_TARIFFS, weekend)}
        # Saturday 2026-04-18 12:00–14:00 at 5.0, cheapest that day 3.0
        b = cost_breakdown([(self.utc(2026, 4, 18, 12), self.utc(2026, 4, 18, 14), 2)], loc)
        assert b == pytest.approx({"cost": 10.0, "kwh": 2.0, "cheapest_cost": 6.0, "cheap_kwh": 0.0})

    def test_matches_calculate_cost(self):
        from pricing import cost_breakdown
        start, end = self.utc(2026, 4, 13, 11, 7), self.utc(2026, 4, 13, 16, 41)
        assert cost_breakdown([(start, end, 13.3)], LOCATION)["cost"] == pytest.approx(
            calculate_cost(start, end, 13.3, LOCATION), abs=1e-4)


class TestPriceLists:
    """tariffs is a list of price lists valid from a local date."""
    OLD = [{"from": "00:00", "to": "24:00", "price": 4.0}]
    NEW = [{"from": "00:00", "to": "24:00", "price": 6.0}]

    def _loc(self, tz="Europe/Prague"):
        return {**LOCATION, "timezone": tz, "tariffs": [
            {"valid_from": "2025-07-01", "weekday": self.NEW, "weekend": self.NEW},
            {"valid_from": "2024-01-01", "weekday": self.OLD, "weekend": self.OLD},
        ]}

    def _utc(self, *args):
        return datetime(*args, tzinfo=timezone.utc)

    def test_price_list_by_date(self):
        loc = self._loc()
        assert calculate_cost(self._utc(2025, 3, 1, 10), self._utc(2025, 3, 1, 11), 1.0, loc) == 4.0
        assert calculate_cost(self._utc(2025, 8, 1, 10), self._utc(2025, 8, 1, 11), 1.0, loc) == 6.0

    def test_oldest_price_list_also_applies_before_its_date(self):
        loc = self._loc()
        assert calculate_cost(self._utc(2022, 5, 1, 10), self._utc(2022, 5, 1, 11), 1.0, loc) == 4.0

    def test_switch_at_local_midnight(self):
        """1 kWh 23:30–00:30 CEST across 2025-07-01 → half old (4.0), half new (6.0)."""
        loc = self._loc()
        start = self._utc(2025, 6, 30, 21, 30)   # 23:30 CEST
        end = self._utc(2025, 6, 30, 22, 30)     # 00:30 CEST on July 1
        assert calculate_cost(start, end, 1.0, loc) == pytest.approx(5.0)

    def test_date_objects_from_yaml(self):
        from datetime import date
        loc = {**self._loc(), "tariffs": [
            {"valid_from": date(2024, 1, 1), "weekday": self.OLD, "weekend": self.OLD}]}
        validate_location(loc)
        assert calculate_cost(self._utc(2025, 3, 1, 10), self._utc(2025, 3, 1, 11), 1.0, loc) == 4.0

    @pytest.mark.parametrize("tariffs, message", [
        ([], "no price lists"),
        ({"weekday": [], "weekend": []}, "no price lists"),
        ([{"valid_from": "2024-13-01", "weekday": OLD, "weekend": OLD}], "invalid start date"),
        ([{"weekday": OLD, "weekend": OLD}], "invalid start date"),
        ([{"valid_from": "2024-01-01", "weekday": OLD, "weekend": OLD},
          {"valid_from": "2024-01-01", "weekday": OLD, "weekend": OLD}],
         "two price lists start on 2024-01-01"),
        ([{"valid_from": "2024-01-01", "weekday": OLD, "weekend": OLD},
          {"valid_from": "2025-01-01", "weekday": [{"from": "00:00", "to": "12:00", "price": 1}],
           "weekend": OLD}], "from 2025-01-01: no tariff after 12:00"),
    ])
    def test_invalid_price_lists(self, tariffs, message):
        with pytest.raises(ValueError, match=message):
            validate_location({**LOCATION, "tariffs": tariffs})


class TestValidateLocation:
    def _loc(self, weekday):
        return {**LOCATION, "tariffs": prices(weekday, FLAT_TARIFFS)}

    def test_valid_config(self):
        validate_location(LOCATION)

    def test_shipped_config_is_valid(self):
        import yaml
        cfg = yaml.safe_load(open("config.yaml"))
        for loc in cfg["LOCATIONS"]:
            validate_location({**loc, "timezone": loc.get("timezone", cfg["TIMEZONE"])})

    @pytest.mark.parametrize("weekday, message", [
        ([{"from": "00:00", "to": "06:00", "price": 1}, {"from": "07:00", "to": "24:00", "price": 1}],
         "no tariff between 06:00 and 07:00"),
        ([{"from": "00:00", "to": "12:00", "price": 1}, {"from": "11:00", "to": "24:00", "price": 1}],
         "overlapping"),
        ([{"from": "00:00", "to": "22:00", "price": 1}], "no tariff after 22:00"),
        ([{"from": "22:00", "to": "06:00", "price": 1}, {"from": "06:00", "to": "22:00", "price": 1}],
         "crossing midnight"),
        ([{"from": "00:00", "to": "24:00"}], "invalid block"),
        ([{"from": "00:00", "to": "24:00", "price": -1}], "negative price"),
        ([], "no tariffs defined"),
    ])
    def test_invalid_tariffs(self, weekday, message):
        with pytest.raises(ValueError, match=message):
            validate_location(self._loc(weekday))

    def test_unknown_timezone(self):
        with pytest.raises(ValueError, match="unknown timezone"):
            validate_location({**LOCATION, "timezone": "Mars/Olympus"})

    def test_missing_key(self):
        loc = {k: v for k, v in LOCATION.items() if k != "currency"}
        with pytest.raises(ValueError, match="missing 'currency'"):
            validate_location(loc)


class TestEnergyProfile:
    START = datetime(2026, 4, 13, 18, 0, tzinfo=timezone.utc)
    END = datetime(2026, 4, 14, 2, 0, tzinfo=timezone.utc)

    def _t(self, day, hour, minute=0):
        return datetime(2026, 4, day, hour, minute, tzinfo=timezone.utc)

    def test_no_samples_is_uniform(self):
        assert energy_profile([], self.START, self.END, 10.0) == [(self.START, self.END, 10.0)]

    def test_uses_energy_deltas_and_scales_to_total(self):
        samples = [
            (self._t(13, 18), Decimal("0.00"), 0),
            (self._t(14, 0), Decimal("0.00"), 0),   # waiting for scheduled start
            (self._t(14, 1), Decimal("5.00"), 11),
            (self._t(14, 2), Decimal("10.00"), 11),
        ]
        profile = energy_profile(samples, self.START, self.END, 12.0)  # e.g. energy_used
        assert [(a, b) for a, b, _ in profile] == [
            (self._t(14, 0), self._t(14, 1)), (self._t(14, 1), self._t(14, 2))]
        assert sum(k for _, _, k in profile) == pytest.approx(12.0)
        assert profile[0][2] == pytest.approx(6.0)

    def test_falls_back_to_power(self):
        samples = [
            (self._t(13, 18), None, 0),
            (self._t(14, 0), None, 0),
            (self._t(14, 1), None, 10),
            (self._t(14, 2), None, 10),
        ]
        profile = energy_profile(samples, self.START, self.END, 10.0)
        # 18:00–00:00 avg 0 kW → no energy; 00:00–01:00 avg 5 kW; 01:00–02:00 avg 10 kW
        assert [k for _, _, k in profile] == [pytest.approx(10 / 3), pytest.approx(20 / 3)]

    def test_useless_samples_are_uniform(self):
        samples = [(self._t(13, 18), Decimal("1.0"), 0), (self._t(13, 19), Decimal("1.0"), 0)]
        assert energy_profile(samples, self.START, self.END, 5.0) == [(self.START, self.END, 5.0)]


class TestProcessSession:
    LOC = {**LOCATION, "timezone": "UTC"}

    def test_scheduled_charging_priced_in_actual_charging_window(self):
        """Plugged in 18:00 (VT), charged only 00:00–02:00 (NT) → NT price."""
        from importer import process_session
        session = {
            "id": 1,
            "start_date": datetime(2026, 4, 13, 18, 0),  # naive UTC, Monday
            "end_date": datetime(2026, 4, 14, 2, 0),
            "latitude": Decimal("49.195100"),
            "longitude": Decimal("16.606800"),
            "kwh": 10.0,
        }
        samples = [
            (datetime(2026, 4, 13, 18, 0), Decimal("0.00"), 0),
            (datetime(2026, 4, 14, 0, 0), Decimal("0.00"), 0),
            (datetime(2026, 4, 14, 2, 0), Decimal("10.00"), 5),
        ]
        cost, name = process_session(session, [self.LOC], "CZK", lambda _id: samples)
        assert name == "home"
        assert cost == pytest.approx(40.0)  # 10 kWh × 4.0 NT


# ─── importer.py ──────────────────────────────────────────────────────────────

class TestAsUtc:
    def test_naive_is_treated_as_utc(self, monkeypatch):
        import time

        from importer import as_utc
        # Even with a non-UTC host timezone, naive DB timestamps are UTC.
        monkeypatch.setenv("TZ", "America/New_York")
        time.tzset()
        try:
            dt = as_utc(datetime(2026, 1, 12, 5, 30))
        finally:
            monkeypatch.delenv("TZ")
            time.tzset()
        assert dt == datetime(2026, 1, 12, 5, 30, tzinfo=timezone.utc)

    def test_aware_is_converted(self):
        from datetime import timedelta

        from importer import as_utc
        cet = timezone(timedelta(hours=1))
        assert as_utc(datetime(2026, 1, 12, 6, 30, tzinfo=cet)) == \
            datetime(2026, 1, 12, 5, 30, tzinfo=timezone.utc)


class TestBilledEnergy:
    def test_prefers_used(self):
        from importer import billed_energy
        assert billed_energy(Decimal("10.00"), Decimal("11.50")) == pytest.approx(11.5)

    def test_used_missing_falls_back_to_added(self):
        from importer import billed_energy
        assert billed_energy(Decimal("10.00"), None) == pytest.approx(10.0)

    def test_used_never_below_added(self):
        from importer import billed_energy
        assert billed_energy(Decimal("10.00"), Decimal("9.00")) == pytest.approx(10.0)


class TestFallback:
    START = datetime(2025, 3, 31, 22, 30)   # naive UTC = 1 April 00:30 in Prague

    def session(self, **kw):
        return {"start_date": self.START, "kwh": 10.0, "fast": False, **kw}

    def test_off_when_missing_or_empty(self):
        from importer import prepare_fallback
        assert prepare_fallback(None) is None
        assert prepare_fallback({}) is None

    def test_parses_price_and_date(self):
        from datetime import date

        from importer import prepare_fallback
        assert prepare_fallback({"price": "6,5", "valid_from": "2025-04-01"}) == {
            "price": 6.5, "valid_from": date(2025, 4, 1)}
        assert prepare_fallback({"price": 0}) == {"price": 0.0, "valid_from": None}

    @pytest.mark.parametrize("value", [
        {"price": -1}, {"price": "abc"}, {"price": None}, {"price": "nan"},
        {"price": 5, "valid_from": "1.4.2025"}, "6.5"])
    def test_invalid(self, value):
        from importer import ConfigError, prepare_fallback
        with pytest.raises(ConfigError):
            prepare_fallback(value)

    def test_cost(self):
        from importer import fallback_cost, prepare_fallback
        fb = prepare_fallback({"price": 6.5})
        assert fallback_cost(self.session(), fb, "Europe/Prague") == pytest.approx(65.0)

    def test_dc_fast_charging_is_never_priced(self):
        from importer import fallback_cost, prepare_fallback
        fb = prepare_fallback({"price": 6.5})
        assert fallback_cost(self.session(fast=True), fb, "Europe/Prague") is None

    def test_valid_from_uses_local_date(self):
        from importer import fallback_cost, prepare_fallback
        fb = prepare_fallback({"price": 6.5, "valid_from": "2025-04-01"})
        assert fallback_cost(self.session(), fb, "Europe/Prague") == pytest.approx(65.0)
        assert fallback_cost(self.session(), fb, "UTC") is None   # still 31 March in UTC

    def test_config_with_only_a_fallback_is_valid(self):
        from importer import prepare_config
        cfg = prepare_config({"BASE_CURRENCY": "CZK", "LOCATIONS": [], "FALLBACK": {"price": 6}})
        assert cfg["FALLBACK"]["price"] == 6.0

    def test_config_without_locations_and_fallback_is_invalid(self):
        from importer import ConfigError, prepare_config
        with pytest.raises(ConfigError):
            prepare_config({"BASE_CURRENCY": "CZK", "LOCATIONS": []})


class TestDbSettings:
    def test_defaults(self):
        from importer import db_settings
        assert db_settings(None, env={}) == {
            "host": "database", "port": 5432, "dbname": "teslamate",
            "user": "teslamate", "password": "teslamate"}

    def test_env_overrides_config(self):
        from importer import db_settings
        cfg = {"host": "db", "port": 5432, "password": "from-config"}
        env = {"DATABASE_PASS": "secret", "DATABASE_PORT": "6543", "DATABASE_HOST": ""}
        settings = db_settings(cfg, env=env)
        assert settings["password"] == "secret"
        assert settings["port"] == 6543
        assert settings["host"] == "db"  # empty env var is ignored


# ─── fx.py ────────────────────────────────────────────────────────────────────

class _FakeResponse:
    def __init__(self, rates):
        self._rates = rates

    def raise_for_status(self):
        pass

    def json(self):
        return {"base": "EUR", "rates": self._rates}


@pytest.fixture
def fake_fx(monkeypatch):
    """Patch requests.get in fx with fixed EUR rates and record the calls."""
    import fx
    calls = []
    rates = {"CZK": 25.0, "CHF": 0.95}

    def fake_get(url, params, timeout):
        calls.append((url, params))
        return _FakeResponse({params["symbols"]: rates[params["symbols"]]})

    monkeypatch.setattr(fx.requests, "get", fake_get)
    monkeypatch.setattr(fx, "_cache", {})
    return calls


class TestFx:
    def test_convert_via_eur(self, fake_fx):
        from fx import convert
        # 25 CZK = 1 EUR = 0.95 CHF
        assert convert(25.0, "CZK", "CHF", datetime(2026, 1, 13)) == pytest.approx(0.95)
        url, params = fake_fx[0]
        assert url == "https://api.frankfurter.dev/v1/2026-01-13"
        assert params == {"base": "EUR", "symbols": "CZK"}

    def test_same_currency_no_request(self, fake_fx):
        from fx import convert
        assert convert(10.0, "czk", "CZK", datetime(2026, 1, 13)) == 10.0
        assert fake_fx == []

    def test_process_session_uses_local_date(self, fake_fx):
        """Session at 00:30 CET on Jan 13 = 23:30 UTC on Jan 12 → rate of Jan 13."""
        from importer import process_session
        loc = {**LOCATION, "timezone": "Europe/Prague"}
        session = {
            "id": 1,
            "start_date": datetime(2026, 1, 12, 23, 30),  # naive UTC
            "end_date": datetime(2026, 1, 13, 0, 30),
            "latitude": 49.1951, "longitude": 16.6068, "kwh": 1.0,
        }
        process_session(session, [loc], "CHF")
        assert {url for url, _ in fake_fx} == {"https://api.frankfurter.dev/v1/2026-01-13"}



class TestGrafanaDashboard:
    """grafana/charging-costs.json — structure; its SQL runs in tests_integration.py."""

    @pytest.fixture
    def dashboard(self):
        import json
        import os
        with open(os.path.join(os.path.dirname(__file__), "grafana", "charging-costs.json")) as f:
            return json.load(f)

    def test_uses_teslamate_datasource(self, dashboard):
        for panel in dashboard["panels"]:
            assert panel["datasource"]["uid"] == "TeslaMate", panel["title"]
            for target in panel["targets"]:
                assert target["datasource"]["uid"] == "TeslaMate"
                assert target["rawSql"].strip()

    def test_variables_are_defined(self, dashboard):
        import re
        defined = {v["name"] for v in dashboard["templating"]["list"]}
        text = " ".join([p["title"] for p in dashboard["panels"]]
                        + [t["rawSql"] for p in dashboard["panels"] for t in p["targets"]])
        used = set(re.findall(r"\$(?!__)(\w+)", text))
        assert used <= defined, used - defined

    def test_titles_are_unique(self, dashboard):
        titles = [p["title"] for p in dashboard["panels"]]
        assert len(titles) == len(set(titles))

    def test_layout(self, dashboard):
        ids = [p["id"] for p in dashboard["panels"]]
        assert len(ids) == len(set(ids))
        cells = set()
        for p in dashboard["panels"]:
            g = p["gridPos"]
            assert g["x"] + g["w"] <= 24, p["title"]
            new = {(x, y) for x in range(g["x"], g["x"] + g["w"]) for y in range(g["y"], g["y"] + g["h"])}
            assert not cells & new, f"{p['title']} overlaps another panel"
            cells |= new
