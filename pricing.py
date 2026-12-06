import logging
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from i18n import _

log = logging.getLogger(__name__)

MINUTES_PER_DAY = 24 * 60


def parse_time(t: str) -> int:
    """
    Parse an ``HH:MM`` string into minutes since midnight (0–1440).

    ``"24:00"`` is allowed and means end of day (1440).
    """
    t = t.strip()
    if t == "24:00":
        return MINUTES_PER_DAY
    parsed = datetime.strptime(t, "%H:%M").time()
    return parsed.hour * 60 + parsed.minute


@lru_cache(maxsize=None)
def _zone(name: str) -> ZoneInfo:
    return ZoneInfo(name)


def location_zone(location: dict) -> ZoneInfo:
    """Return the timezone in which the location's tariff times are defined."""
    name = location.get("timezone")
    if not name:
        raise ValueError(f"Location '{location['name']}' has no 'timezone' defined.")
    return _zone(name)


def parse_date(value) -> date:
    """Parse a price list's ``valid_from`` (``date`` from YAML or ``YYYY-MM-DD``)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value).strip())


def tariff_periods(location: dict) -> list:
    """
    Return the location's price lists as ``[(valid_from, period), ...]``, oldest first.

    ``tariffs`` is a list of price lists, each with ``valid_from`` (local date)
    and ``weekday`` / ``weekend`` blocks.  A price list applies from 00:00
    local time on its ``valid_from`` until the next one starts; the oldest
    one also applies to everything before its date.
    """
    return sorted(((parse_date(p["valid_from"]), p) for p in location["tariffs"]),
                  key=lambda item: item[0])


def period_for(periods: list, day: date) -> dict:
    """The price list valid on *day* (see :func:`tariff_periods`)."""
    chosen = periods[0][1]
    for valid_from, period in periods:
        if valid_from <= day:
            chosen = period
        else:
            break
    return chosen


def get_tariff_blocks(location: dict, dt: datetime, periods: list = None) -> list:
    """Return the tariff blocks for the given local datetime (price list + day type)."""
    periods = periods or tariff_periods(location)
    period = period_for(periods, dt.date())
    key = "weekday" if dt.weekday() < 5 else "weekend"
    blocks = period.get(key) or []
    if not blocks:
        raise ValueError(
            f"Location '{location['name']}' has no tariffs defined for '{key}'."
        )
    return blocks


def find_tariff(blocks: list, current_time: time) -> dict | None:
    """
    Return the tariff block that covers *current_time*, or None.

    Blocks are half-open intervals ``[from, to)``, so a boundary minute such as
    06:00 belongs to the block that *starts* at 06:00.
    """
    minute = current_time.hour * 60 + current_time.minute + current_time.second / 60
    for block in blocks:
        if parse_time(block["from"]) <= minute < parse_time(block["to"]):
            return block
    return None


class TariffGapError(ValueError):
    """Raised when part of a session is not covered by any tariff block."""


def validate_location(location: dict) -> None:
    """
    Check a location config and raise ``ValueError`` with a clear message.

    ``tariffs`` must be a non-empty list of price lists with distinct
    ``valid_from`` dates.  In each, ``weekday`` / ``weekend`` must be a list
    of blocks that together cover 00:00–24:00 exactly once (no gaps, no
    overlaps) with ``from < to``.
    A block crossing midnight (e.g. 22:00–06:00) must be split into
    22:00–24:00 and 00:00–06:00.
    """
    name = location.get("name", "<unnamed>")
    for key in ("name", "lat", "lon", "radius_m", "currency", "tariffs"):
        if key not in location:
            raise ValueError(_("Location '%(name)s': missing '%(key)s'.", name=name, key=key))

    if not location.get("timezone"):
        raise ValueError(_("Location '%(name)s': missing 'timezone'.", name=name))
    try:
        ZoneInfo(location["timezone"])
    except Exception as e:  # ZoneInfoNotFoundError, malformed keys
        raise ValueError(_("Location '%(name)s': unknown timezone '%(tz)s'.",
                           name=name, tz=location.get("timezone"))) from e

    periods = location["tariffs"]
    if not isinstance(periods, list) or not periods:
        raise ValueError(_("Location '%(name)s': no price lists defined.", name=name))
    seen = set()
    for period in periods:
        raw = period.get("valid_from") if isinstance(period, dict) else None
        try:
            valid_from = parse_date(raw)
        except (TypeError, ValueError) as e:
            raise ValueError(_("Location '%(name)s': invalid start date '%(date)s' of a price "
                               "list (expected YYYY-MM-DD).", name=name, date=raw)) from e
        if valid_from in seen:
            raise ValueError(_("Location '%(name)s': two price lists start on %(date)s.",
                               name=name, date=valid_from.isoformat()))
        seen.add(valid_from)
        _validate_period(name, period, valid_from)


def _validate_period(name: str, period: dict, valid_from: date) -> None:
    hhmm = lambda m: f"{m // 60:02d}:{m % 60:02d}"  # noqa: E731
    for day_type in ("weekday", "weekend"):
        days = _("%(days)s from %(date)s",
                 days=_("Monday – Friday") if day_type == "weekday" else _("Saturday – Sunday"),
                 date=valid_from.isoformat())
        blocks = period.get(day_type)
        if not blocks:
            raise ValueError(_("Location '%(name)s', %(days)s: no tariffs defined.",
                               name=name, days=days))

        parsed = []
        for block in blocks:
            where = dict(name=name, days=days, block=block)
            try:
                start, end = parse_time(str(block["from"])), parse_time(str(block["to"]))
                price = float(block["price"])
            except (KeyError, TypeError, ValueError) as e:
                raise ValueError(_("Location '%(name)s', %(days)s: invalid block %(block)s. "
                                   "Expected from and to as HH:MM and a price.", **where)) from e
            if start >= end:
                raise ValueError(_("Location '%(name)s', %(days)s: block %(block)s must start "
                                   "before it ends. Split blocks crossing midnight into two "
                                   "(…–24:00 and 00:00–…).", **where))
            if price < 0:
                raise ValueError(_("Location '%(name)s', %(days)s: negative price in block "
                                   "%(block)s.", **where))
            parsed.append((start, end))

        expected = 0
        for start, end in sorted(parsed):
            if start > expected:
                raise ValueError(_("Location '%(name)s', %(days)s: no tariff between %(start)s "
                                   "and %(end)s.", name=name, days=days,
                                   start=hhmm(expected), end=hhmm(start)))
            if start < expected:
                raise ValueError(_("Location '%(name)s', %(days)s: overlapping blocks around "
                                   "%(time)s.", name=name, days=days, time=hhmm(start)))
            expected = end
        if expected != MINUTES_PER_DAY:
            raise ValueError(_("Location '%(name)s', %(days)s: no tariff after %(time)s "
                               "(the last block must end at 24:00).",
                               name=name, days=days, time=hhmm(expected)))


def energy_profile(samples: list, start: datetime, end: datetime, total_kwh: float) -> list:
    """
    Distribute *total_kwh* over time using TeslaMate ``charges`` samples.

    Args:
        samples:   ``[(date, charge_energy_added, charger_power_kw), ...]`` sorted
                   by date; dates are timezone-aware, energy is cumulative kWh.
        start/end: Session boundaries, used for the uniform fallback.
        total_kwh: Energy to distribute (the profile is scaled to this total).

    Returns:
        ``[(segment_start, segment_end, kwh), ...]``.

    Each interval between two consecutive samples is weighted by the increase
    of the cumulative ``charge_energy_added``.  If that gives nothing usable,
    the average ``charger_power`` × duration is used instead.  If the samples
    carry no information at all, the energy is spread evenly over the session.
    Periods where the car is plugged in but not charging thus get no energy.
    """
    total_kwh = float(total_kwh)
    uniform = [(start, end, total_kwh)]

    def weighted(pairs):
        return [(a, b, w) for a, b, w in pairs if w > 0 and b > a]

    # 1) Increase of cumulative energy between consecutive samples.
    with_energy = [(d, float(e)) for d, e, _ in samples if e is not None]
    segments = weighted(
        (d1, d2, e2 - e1) for (d1, e1), (d2, e2) in zip(with_energy, with_energy[1:], strict=False)
    )

    # 2) Fallback: average charger power × time.
    if not segments:
        with_power = [(d, float(p)) for d, _, p in samples if p is not None]
        segments = weighted(
            (d1, d2, (p1 + p2) / 2 * (d2 - d1).total_seconds() / 3600)
            for (d1, p1), (d2, p2) in zip(with_power, with_power[1:], strict=False)
        )

    if not segments:
        return uniform

    weight_sum = sum(w for _, _, w in segments)
    scale = total_kwh / weight_sum
    return [(a, b, w * scale) for a, b, w in segments]


def calculate_cost(start: datetime, end: datetime, kwh: float, location: dict) -> float:
    """
    Calculate the cost of a session with energy spread evenly over its duration.

    See :func:`calculate_cost_profile` for details; this is the single-segment case.
    """
    return calculate_cost_profile([(start, end, kwh)], location)


def calculate_cost_profile(segments: list, location: dict) -> float:
    """
    Calculate the electricity cost of an energy profile.

    Each segment ``(start, end, kwh)`` is split into buckets aligned to whole
    clock minutes (the first and last bucket may be shorter).  The segment's
    energy is spread evenly over its buckets and each bucket is priced at the
    tariff active during it.  As tariff boundaries fall on whole minutes,
    every bucket lies in exactly one tariff block.

    Args:
        segments: ``[(start, end, kwh), ...]`` with timezone-aware datetimes.
        location: Location config dict (must contain 'tariffs', 'name' and
                  'timezone').  Tariff times and weekday/weekend are evaluated
                  in the location's local time, including DST changes.

    Returns:
        Total cost in the location's currency (rounded to 4 decimal places).

    Raises:
        TariffGapError: if any part of the profile has no matching tariff.
    """
    return round(cost_breakdown(segments, location)["cost"], 4)


def cost_breakdown(segments: list, location: dict) -> dict:
    """
    Price an energy profile (see :func:`calculate_cost_profile`) and compare it
    with charging the same energy at the cheapest price of each day.

    Returns ``{"cost", "kwh", "cheapest_cost", "cheap_kwh"}``: the real cost,
    the energy, the cost if every kWh had been charged in the cheapest block of
    its day's tariff, and the energy that was charged in that cheapest block.

    Raises:
        TariffGapError: if any part of the profile has no matching tariff.
    """
    tz = location_zone(location)
    periods = tariff_periods(location)
    result = {"cost": 0.0, "kwh": 0.0, "cheapest_cost": 0.0, "cheap_kwh": 0.0}
    gap_minutes = 0.0

    for start, end, kwh in segments:
        kwh = float(kwh)  # psycopg2 returns numeric columns as Decimal
        duration_s = (end - start).total_seconds()
        if duration_s <= 0:
            continue

        kwh_per_s = kwh / duration_s
        current = start

        while current < end:
            # Advance to the next whole minute (or the segment end).
            next_minute = current.replace(second=0, microsecond=0) + timedelta(minutes=1)
            step_end = min(next_minute, end)
            step_s = (step_end - current).total_seconds()

            local = current.astimezone(tz)
            blocks = get_tariff_blocks(location, local, periods)
            tariff = find_tariff(blocks, local.time())

            if tariff is None:
                gap_minutes += step_s / 60
            else:
                energy = kwh_per_s * step_s
                cheapest = min(b["price"] for b in blocks)
                result["cost"] += energy * tariff["price"]
                result["kwh"] += energy
                result["cheapest_cost"] += energy * cheapest
                if tariff["price"] <= cheapest:
                    result["cheap_kwh"] += energy

            current = step_end

    if gap_minutes:
        # Never return a partial cost — a wrong value would be written to TeslaMate.
        raise TariffGapError(
            f"Location '{location['name']}': {gap_minutes:.1f} minute(s) had no matching "
            "tariff. Check your tariff config for gaps."
        )

    return result
