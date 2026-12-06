# ⚡ TeslaMate Private Charging Costs

[![CI](https://github.com/kalich5/teslamate-private-charging-costs/actions/workflows/ci.yml/badge.svg)](https://github.com/kalich5/teslamate-private-charging-costs/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue?logo=python)](https://www.python.org)

Charging costs for your **private chargers** (home, work, cottage, …) in [TeslaMate](https://github.com/teslamate-org/teslamate), with time-of-use tariffs (peak / off-peak, weekends), price lists that change over time, and a simple web page to manage it all.

![Locations overview](docs/locations.png)

---

## ✨ Features

| | |
|---|---|
| 🖥 **Web interface** | Runs next to Grafana at `/private-charging`, in TeslaMate's look and in TeslaMate's languages |
| 📍 **Locations from TeslaMate** | Pick one of your TeslaMate geo-fences — name, coordinates and radius are filled in |
| ⏱ **Time-of-use tariffs** | Any number of time blocks with their own price, separately for Monday–Friday and Saturday–Sunday |
| 🗓 **Price lists over time** | A new contract from 1 July? Add a price list valid from that date and keep the old ones as history |
| ↩️ **Recalculate the past** | Price all past charges at a location for a chosen period — e.g. right after installing |
| 🔌 **Accurate** | Uses TeslaMate's charging samples, so scheduled charging (plugged in at 6 pm, charging at night) is priced at the night rate; bills the energy taken from the grid incl. charging losses |
| 🏠 **Charging elsewhere** | Optional flat rate per kWh for AC charges outside your locations (at friends, at work); DC fast charging is never touched |
| 💡 **Savings** | Shows how much energy was charged at the cheapest price and what charging all of it then would have saved |
| 💱 **Currencies** | Bill in CZK, show in CHF — converted with the ECB rate of the charging day |
| 🔒 **Safe** | Fills in only charges without a cost; overwriting happens only when you explicitly recalculate, after a preview |
| 📊 **Grafana** | Writes to `charging_processes.cost`, so TeslaMate's dashboards show the costs; plus a ready-made [Charging Costs dashboard](#-grafana-dashboard) |

Out of scope: Superchargers and public DC charging (TeslaMate or a dedicated importer handle those).

---

## 🚀 Quick start (Docker)

You need a running TeslaMate stack (Docker Compose). This tool joins its Docker network and reads/writes its database.

**1. Get the code**

```bash
git clone https://github.com/kalich5/teslamate-private-charging-costs.git
```

```bash
cd teslamate-private-charging-costs
```

**2. Configure** — copy the template and set at least `WEB_PASSWORD` and `DATABASE_PASS` (the same password as in your TeslaMate setup):

```bash
cp .env.example .env
```

```bash
nano .env
```

The container joins TeslaMate's Docker network, which Compose calls `<folder>_default` — `teslamate_default` for a stack in a folder named `teslamate`. If yours is different, set `TESLAMATE_NETWORK` in `.env`. Find the name with:

```bash
docker network ls | grep teslamate
```

**3. Create the data folder** for the configuration (the container makes it writable for itself on start):

```bash
mkdir -p data
```

**4. Start**

```bash
docker compose up -d --build
```

**5. Open** `http://<your-server>:4001/private-charging` and log in as `admin` with your `WEB_PASSWORD`.

The address is made of the server's IP or name, the port (`PRIVATE_COSTS_PORT` in `.env`, default `4001`) and the path (`ROOT_PATH`, default `/private-charging`). Using TeslaMate with a domain and Traefik (Grafana at `https://<domain>/grafana`)? Then the page can be at `https://<domain>/private-charging` — see [Behind a reverse proxy](#behind-a-reverse-proxy-next-to-grafana).

### Before you start

- **Back up the TeslaMate database** — this tool writes costs into it. In your TeslaMate folder:

  ```bash
  docker compose exec -T database pg_dump -U teslamate teslamate > teslamate.bck
  ```

- **Costs set on a TeslaMate geo-fence** (*Geo-Fences → Charging Costs* in TeslaMate) are written by TeslaMate itself when a charge ends, so this tool will not touch those charges. Remove that cost in TeslaMate for locations you price here.

### First steps

1. **Settings** — check the currency used in TeslaMate and your time zone.
2. **Add location** — pick your TeslaMate geo-fence (e.g. *Home*), set the currency of your electricity bill and enter the price list: time blocks and prices per kWh.
3. Did your prices change in the past? Add a price list for each period with **New price list from date**.
4. **Recalculate** — fill in the costs of your past charges at that location (preview first).
5. From now on new charges are priced automatically every few hours.

---

## 🖥 Using the web interface

### Locations and price lists

Each location has one or more **price lists**. A price list is valid from its date until the next one starts; the oldest one also covers all earlier charges. Keep old price lists — they are your history and are needed to recalculate past charges.

![Price list editor](docs/price-list.png)

- Times are 24-hour `HH:MM`; the last block ends at `24:00`. A block over midnight (e.g. 22:00–06:00) is entered as 22:00–24:00 and 00:00–06:00.
- **Add time block** splits the last block in two. Changing a block's end moves the next block's start, so the day stays covered.
- The coloured bar shows the day at a glance (green = cheapest, red = most expensive) and marks gaps or overlaps while you type. A price list with gaps or overlaps cannot be saved.
- **Same as Monday – Friday** uses the weekday blocks for the weekend too.
- **New price list from date** copies the current price list, so you only change what changed.
- Tariff times are local times of the location (default time zone in Settings, or one per location). Summer time is handled automatically.

### Charging costs

- **Preview** shows which charges would get a cost; **Calculate and save** writes them.
- The same runs automatically every *N* hours (Settings → *Run automatically every*, default 6; `0` turns it off).
- Only charges **without a cost** are touched. Costs entered in TeslaMate or calculated earlier stay as they are.

### Charging elsewhere (flat rate)

*Settings → Charging elsewhere*: one price per kWh (in the TeslaMate currency) for AC charges outside all your locations that have no cost — at friends, at work, at a cottage. Optionally only for charges from a date, so old charges stay empty.

- **DC fast charging (Supercharger, Ionity, …) is never priced** — TeslaMate marks it with `fast_charger_present`. Its real cost comes from the operator, e.g. from [teslamate-supercharger-costs](https://github.com/kalich5/teslamate-supercharger-costs), which would otherwise see a cost already set and skip the charge.
- A public AC charger paid by card also gets the flat rate; correct it in TeslaMate if needed — it will not be overwritten.
- Recalculation is per location and never applies the flat rate.

### Savings

![Savings](docs/savings.png)

For a location and a period (default: the last 12 months), month by month: how much of the energy was charged at the **cheapest price of the day** and what the same energy would have cost if all of it had been charged at that price.

- Calculated from your price lists for AC charges at the location, using TeslaMate's charging samples — not from the costs stored in TeslaMate.
- Amounts are in the location's currency.

### Recalculate

For one location and a date range: preview the previous and the new cost of each charge, then write.

![Recalculation preview](docs/recalculate.png)

> ⚠️ Recalculation **overwrites all costs** of charges at that location in the selected period — including costs entered in TeslaMate and costs calculated earlier.

### Links to TeslaMate and Grafana

If TeslaMate knows its own addresses (*Settings → URLs* in TeslaMate: Web App and Dashboards), the page shows **TeslaMate** and **Dashboards** links in its header, so you can get back in one click. TeslaMate's own header cannot be extended with extra links.

### Charges

The last 100 TeslaMate charges with location, energy from the grid, cost and price per kWh — a quick check that everything adds up.

### Language

The same languages as TeslaMate's web app — Catalan, Chinese (simplified and traditional), Czech, Danish, Dutch, English, Finnish, French, German, Hungarian, Italian, Japanese, Korean, Norwegian, Spanish, Swedish, Thai, Turkish and Ukrainian — chosen the same way: **Settings → Language → Web App**, otherwise your browser's language, otherwise English.

---

## ⚙️ Configuration

### Environment variables (`.env`)

| Variable | Default | |
|---|---|---|
| `WEB_PASSWORD` | – | Password for the web interface. **Set it** — without it anyone who can reach the page can change your tariffs. |
| `WEB_USER` | `admin` | User name for the web interface |
| `SECRET_KEY` | random | Signs the session cookie; set it to stay logged in across restarts |
| `DATABASE_HOST` | `database` | TeslaMate's PostgreSQL — same variable names as in TeslaMate |
| `DATABASE_PORT` | `5432` | |
| `DATABASE_NAME` | `teslamate` | |
| `DATABASE_USER` | `teslamate` | |
| `DATABASE_PASS` | `teslamate` | |
| `TESLAMATE_NETWORK` | `teslamate_default` | Docker network of your TeslaMate stack |
| `PRIVATE_COSTS_PORT` | `4001` | Port on the host |
| `ROOT_PATH` | `/private-charging` | URL path of the web interface |
| `COMPOSE_FILE` | – | `docker-compose.yml:docker-compose.traefik.yml` to serve the page through TeslaMate's Traefik ([see below](#teslamates-traefik-setup-one-domain-grafana-at-grafana)) |
| `PRIVATE_COSTS_HOST` | – | Your TeslaMate domain, for the Traefik setup |

### `config.yaml`

Everything you set in the web interface is stored in `data/config.yaml` (a `.bak` copy of the previous version is kept). You can also edit it by hand — comments are not preserved when saving from the web interface.

```yaml
BASE_CURRENCY: CZK          # currency of the costs in TeslaMate
TIMEZONE: Europe/Prague     # tariff times are local times in this zone
SCHEDULE_HOURS: 6           # automatic run interval, 0 = off

FALLBACK:                   # optional: AC charges outside all locations
  price: 6.5                # per kWh in BASE_CURRENCY
  valid_from: 2026-01-01    # optional: only charges from this local date

LOCATIONS:
  - name: Home
    lat: 49.1951
    lon: 16.6068
    radius_m: 80
    currency: CZK            # currency of your electricity bill
    # timezone: Europe/Prague   # optional, overrides TIMEZONE

    tariffs:                 # price lists
      - valid_from: 2024-01-01
        weekday:             # Monday–Friday
          - { from: "00:00", to: "06:00", price: 4.1 }   # off-peak
          - { from: "06:00", to: "12:00", price: 7.4 }   # peak
          - { from: "12:00", to: "15:00", price: 4.1 }
          - { from: "15:00", to: "24:00", price: 7.4 }
        weekend:             # Saturday–Sunday
          - { from: "00:00", to: "24:00", price: 4.1 }

      - valid_from: 2025-07-01                           # new contract
        weekday:
          - { from: "00:00", to: "06:00", price: 4.5 }
          - { from: "06:00", to: "24:00", price: 8.2 }
        weekend:
          - { from: "00:00", to: "24:00", price: 4.5 }
```

Rules:

- Prices are per kWh in the location's `currency`.
- Blocks are `[from, to)` — `06:00` belongs to the block that starts at 06:00 — and must cover 00:00–24:00 without gaps or overlaps.
- A price list applies from 00:00 local time on its `valid_from` date. Two price lists cannot start on the same day.
- The configuration is validated before saving and before every run, so no charge is ever written with a partial cost.

### Behind a reverse proxy (next to Grafana)

To serve the page under your TeslaMate domain, e.g. `https://teslamate.example.com/private-charging`, route that path to the container and keep the prefix — the app itself lives under `/private-charging` (change it with `ROOT_PATH`).

#### TeslaMate's Traefik setup (one domain, Grafana at `/grafana`)

If you followed TeslaMate's [Traefik guide](https://docs.teslamate.org/docs/advanced_guides/traefik), add two lines to `.env` — `PRIVATE_COSTS_HOST` is the same domain as `FQDN_TM` in TeslaMate's `.env`:

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.traefik.yml
PRIVATE_COSTS_HOST=teslamate.example.com
```

Then `docker compose up -d --build` as usual. The page is served at `https://teslamate.example.com/private-charging` by TeslaMate's Traefik with its Let's Encrypt certificate (HTTP is redirected to HTTPS), and port 4001 is no longer opened on the host. TeslaMate at `/` and Grafana at `/grafana` keep working. The page keeps its own login (`WEB_PASSWORD`). Requires Docker Compose 2.24 or newer.

#### nginx

```nginx
location /private-charging/ {
    proxy_pass http://127.0.0.1:4001;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

### Command line

The importer can also be run without the web interface:

```bash
docker compose run --rm private-costs python importer.py --dry-run
```

| Option | |
|---|---|
| `--dry-run`, `-n` | Show what would be written, change nothing |
| `--recalculate LOCATION --from YYYY-MM-DD [--to YYYY-MM-DD]` | Recalculate (and **overwrite**) all costs at a location in a period |
| `--config FILE`, `-c` | Config file (default: `$CONFIG_PATH` or `config.yaml`) |
| `--verbose`, `-v` | Also log skipped charges |

---

## 🧠 How it works

```
TeslaMate database
  └─ finished charges without a cost (or a chosen period when recalculating)
        │
        ▼
  match the charge's position to a location (radius)
        │
        ▼
  spread the energy over time using TeslaMate's charging samples
  (waiting for scheduled charging or pauses get no energy)
        │
        ▼
  price every minute with the price list and time block valid then (local time)
        │
        ▼
  convert to TeslaMate's currency (ECB rate of the charging day)
        │
        ▼
  UPDATE charging_processes SET cost = …
```

- **Energy**: the cost is based on `charge_energy_used` — energy taken from the grid, including charging losses, i.e. what your meter measures. If it is missing, `charge_energy_added` is used.
- **Currency**: rates come from the free [Frankfurter API](https://frankfurter.dev/) (ECB reference rates) with EUR as the pivot. On weekends and holidays the last published rate is used.

---

## 📊 Grafana dashboard

[`grafana/charging-costs.json`](grafana/charging-costs.json) is a ready-made **Charging Costs** dashboard for TeslaMate's Grafana:

![Grafana dashboard](docs/grafana.png)

- total cost, energy from the grid, average price per kWh, cost per 100 km;
- charges that still have **no cost** (unknown place, Supercharger not imported yet);
- cost per month and in total **by place** (TeslaMate geo-fence or address; `DC` for fast charging);
- average price per kWh by month, AC vs DC;
- **energy by hour of day** — how much really charges in the cheap hours;
- list of charges with place, kWh, cost and price per kWh.

It reads only TeslaMate's tables, so it also shows costs entered by hand or by other importers.

**Install** — either:

- in Grafana: *Dashboards → New → Import*, upload the JSON file. It uses TeslaMate's data source (`TeslaMate`);
- or let TeslaMate's Grafana load it on start, next to its own dashboards — add a volume to the `grafana` service in TeslaMate's `docker-compose.yml`:

  ```yaml
  grafana:
    volumes:
      - teslamate-grafana-data:/var/lib/grafana
      - ./teslamate-private-charging-costs/grafana/charging-costs.json:/dashboards/charging-costs.json:ro
  ```

At the top of the dashboard, set **Currency** (only a label) and **UTC offset** of your time zone for the hour-of-day chart (+1 in winter, +2 in summer for Central Europe).

---

## 🌍 Translations

Translations live in `translations/<language>/LC_MESSAGES/messages.po` (gettext); English is the source language. Corrections are very welcome — apart from Czech, the translations have not been reviewed by native speakers yet.

After editing a `.po` file, compile it:

```bash
pybabel compile -d translations
```

After changing texts in the code or templates, update all catalogs first:

```bash
pybabel extract -F babel.cfg --no-location --sort-output -o translations/messages.pot .
```

```bash
pybabel update -i translations/messages.pot -d translations --no-location
```

---

## 🧩 Development

```
web.py             Web interface and scheduler (default container command)
importer.py        Importer — reads charges, prices them, writes costs; also the CLI
pricing.py         Price lists and minute-by-minute cost calculation
geo.py             Matching positions to locations (Haversine distance)
fx.py              Currency conversion (Frankfurter API, cached)
i18n.py            Language selection (same rules and languages as TeslaMate)
config_store.py    Reading and writing config.yaml
templates/         Pages (Jinja)
static/            Bundled Bulma CSS, styles, editor JavaScript
translations/      Translations (.po/.mo), babel.cfg for extraction
tests.py           Tests of the calculation
tests_web.py       Tests of the web interface, recalculation and translations
tests_integration.py  Tests against a real TeslaMate database
grafana/           Charging Costs dashboard for TeslaMate's Grafana
ci/                TeslaMate for tests, smoke test of the Docker image
.github/           GitHub Actions (CI) and Dependabot
config.yaml        Example configuration
Dockerfile, docker-entrypoint.sh, docker-compose.yml
docker-compose.traefik.yml   Add-on for TeslaMate's Traefik setup
```

### Tests

| | What | Where |
|---|---|---|
| Unit and web tests | Calculation, price lists, web pages, login, recalculation, translations (complete, compiled, `messages.pot` up to date) | `tests.py`, `tests_web.py` |
| Integration tests | Against a real TeslaMate database: the tables and columns this tool uses, pricing, recalculation, web pages | `tests_integration.py` |
| Smoke test | The Docker image next to TeslaMate: login, pages, saving to a root-owned `./data`, CLI | `ci/smoke-test.sh` |
| Lint | `ruff` | `pyproject.toml` |

GitHub Actions runs all of them on every push and pull request — with Python 3.12 and 3.13, against TeslaMate `latest` with PostgreSQL 19 and 17 (and `edge` for information), and builds the image for amd64 and arm64 (e.g. Raspberry Pi). It also runs every Monday, so a change in TeslaMate is noticed early. Dependabot keeps dependencies up to date.

Run the unit tests and lint locally:

```bash
pip install -r requirements.txt -r requirements-dev.txt
```

```bash
ruff check . && pytest
```

Integration tests need TeslaMate — start it with the CI setup, then run them:

```bash
docker compose -f ci/teslamate.yml up -d && ci/wait-for-teslamate.sh
```

```bash
TESLAMATE_INTEGRATION=1 DATABASE_HOST=localhost DATABASE_PASS=secret pytest tests_integration.py
```

```bash
docker compose -f ci/teslamate.yml down -v
```

---

## 🔒 Safety

- **No silent overwrites** — the normal run fills in only charges without a cost. Only an explicit recalculation overwrites costs, for one location and a chosen period, after a preview.
- **Validated before saving** — price lists with gaps or overlaps are refused, so no charge gets a partial cost.
- **Login and CSRF protection** for the web interface.
- **Non-root container.**

---

## 🔮 Roadmap

- [ ] Home Assistant / HDO integration (automatic tariff switching)

---

## 🤝 Contributing

Pull requests are welcome!

- Keep the code simple and readable
- Add tests and log anything that can fail silently
- Test with a real TeslaMate instance before submitting

---

## 📄 License

MIT License — see [LICENSE](LICENSE).
