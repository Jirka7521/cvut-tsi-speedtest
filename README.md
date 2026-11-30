# CVUT TSI speed-test logger

[![CI](https://github.com/Jirka7521/cvut-tsi-speedtest/actions/workflows/ci.yml/badge.svg)](https://github.com/Jirka7521/cvut-tsi-speedtest/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

An always-running Docker container that measures your internet connection on the Czech
regulator's **[nettest.cz](https://nettest.ctu.gov.cz/)** (ČTÚ NetTest) every 2 hours at
**xx:55** (00:55, 02:55 … 22:55, Europe/Prague) and is idle the rest of the time. Optionally it
also records how much **the rest of your network** was using (read from a UniFi gateway) before
and during each test. Everything is saved to JSON and shown on a small website, where you can
also download the Excel form, filled in.

Built for the lab assignment B2B32TSI "Měření parametrů vyšších komunikačních vrstev
internetové přípojky" at CTU in Prague (ČVUT), which needs ≥ 3 days × 5 measurements per day
at the same times; this container takes 12 per day. The Excel export follows the course form,
so its labels are in Czech; the website and these docs are in English. This is an independent
project, not affiliated with ČVUT, ČTÚ or Ubiquiti (see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).

**Features**

* Scheduled nettest.cz tests (download, upload, RTT) in headless Chromium, each with its public
  result link; one retry on failure and a screenshot of every failed attempt.
* "Rest of network" context from a UniFi gateway (UDR7 tested), with an automatic `ok` / `nok`
  reliability verdict per measurement. Works without it; the UniFi part is then skipped.
* Website: latest values, NGA verdict, time-series, rest-of-network and per-day box-plot
  charts, a "Run test now" button and an optional other-traffic limit.
* Excel export with native box-and-whisker charts, in the layout of the course form.
* Hardened container: read-only filesystem, all capabilities dropped, non-root user, health check.

## Requirements

* A Linux host with **Docker Engine and Docker Compose v2**. It was built and runs on a
  Raspberry Pi 4 (arm64); the image is plain Python plus Playwright's Chromium, so x86-64
  hosts should work too.
* A LAN where the container can get its own address. By default it uses a Docker **macvlan**
  network on **VLAN 133** (192.168.133.0/24), so the switch port of the host must carry that
  VLAN tagged. See [Setup](#setup) to use another VLAN.
* Optional: a **UniFi gateway** with an Integration API key (verified with UniFi Network 10.6.109
  on a UDR7).

| | |
|---|---|
| Website | **http://192.168.133.2/** (the default `SPEEDTEST_IP` in `.env`) |
| Container | `tsi-speedtest` on VLAN 133 (Docker macvlan network `speedTest`, 192.168.133.0/24) |
| Data | `data/measurements.json` (all tests), `data/settings.json` (Excel header), `data/raw/` (raw captures), `data/artifacts/` (screenshots of failed tests) |
| Excel | website → **Download Excel** (or `GET /export.xlsx`) |

## How a measurement works

```
xx:54:00  job fires; sampling starts: this container's own traffic (1 Hz) + UniFi gateway WAN rate (every 3 s)
xx:55:00  60 s baseline done -> headless Chromium opens https://nettest.ctu.gov.cz/cs/Test
          the page's own RMBT websocket test runs (≈ 30–60 s); we capture the values it submits
~xx:56    result saved; sampling continues until the next gateway heartbeat (≤ 45 s)
          failed? one retry after 60 s; still failed -> saved as "failed" with screenshot + error
```

* **Speeds and RTT** are exactly what the nettest.cz page measured and submitted to ČTÚ.
  Each test also gets a public result link (`nettest ↗` on the website, "odkaz" in Excel).
* **Rest of network (UniFi)**: `other = WAN rate of the gateway − this container's own
  traffic`. It is only context: it is never added to or subtracted from the measured speed.
  * **Baseline**: the 60 s before the test. This is the reliable indicator of whether
    something else was using the line. Only router intervals in which this container was
    silent are used, so the start of the test cannot leak into it.
  * **During**: kept in the Log only. The router reports its rate late and only every
    ~2–25 s, while the download and upload phases last ~10 s each, so its figures do not
    line up with the test and the value is often skewed by the test itself.
  * This includes other containers on the same host (for example file-sync jobs). It does
    not include other residents behind a shared NAT (a dorm, an office).
* **Automatic reliability check** (`app/speedtest/quality.py`, fixed rules, no manual or AI
  judgement): every window gets `ok` or `nok` right after the measurement.
  * `nok` when the router's intervals cover too little of the window (baseline < 50 %,
    during < 90 %), when there are fewer than 2 of them, or when it reported no WAN rate.
  * There is no check whether the router reported less WAN traffic than the test itself
    moved; such an interval simply counts as 0 other traffic.
  * Old records are re-checked by themselves at startup whenever the rules change (from
    `data/raw/`, after a backup copy of `measurements.json`).
* **Measurement conditions** for the report:
  * The browser version is in the Log sheet ("typ prohlížeče").
  * The CPU load during the test is logged too. A Raspberry Pi 4 running a browser test
    may top out at about 300–500 Mbit/s.

## Setup

```bash
git clone https://github.com/Jirka7521/cvut-tsi-speedtest.git
cd cvut-tsi-speedtest
./scripts/setup.sh                      # data dir, .env, secrets/unifi_api_key placeholder, Docker network
printf '%s\n' 'YOUR_UNIFI_API_KEY' > secrets/unifi_api_key && chmod 600 secrets/unifi_api_key
docker compose up -d --build
```

Then open the website from another device on the LAN.

* **UniFi API key** (optional):
  * Create it on the router itself: UniFi Network → Settings → Control Plane → Integrations →
    *Create API key*.
  * A cloud key from unifi.ui.com / Site Manager is rejected with 401.
  * Without a key the container still measures; only the "rest of network" data is missing.
  * The site and gateway are discovered automatically. Set `UNIFI_SITE_ID` /
    `UNIFI_GATEWAY_ID` in `.env` only if discovery picks the wrong ones.
  * The UDR7 reports no "gateway" feature, so it is picked by its model name.
    `uplink.rxRateBps` / `txRateBps` refresh every ~2–25 s (most often ~22 s).
* **Router side (VLAN 133):**
  * Network 192.168.133.0/24 with gateway .1.
  * The host's switch port carries VLAN 133 tagged.
  * 192.168.133.2 is allowed out to the internet and to 192.168.133.1 (tcp/443 API,
    udp/tcp 53 DNS).
  * Your LAN can reach 192.168.133.2 on tcp/80.
* **Another VLAN or subnet:** the VLAN, address and gateway above are examples.
  * Run `VLAN=<n> ./scripts/setup.sh`. The script creates the macvlan network
    on `<interface>.<n>` with the subnet 192.168.`<n>`.0/24 and the gateway .1
    (`PARENT=<interface>` overrides the auto-detected interface).
  * Then set `SPEEDTEST_IP`, `SPEEDTEST_DNS` and `UNIFI_URL` in `.env` to addresses in that subnet.
* **Host:** Docker's macvlan driver creates the tagged sub-interface itself
  (`scripts/create-network.sh`), so no netplan change is needed. As with any macvlan setup, the
  Docker host itself cannot open the container's address directly; use another device on the
  LAN or a VPN such as Tailscale.
* **File ownership:** the container runs as the user and group given by `APP_UID` / `APP_GID`
  (default 1000 / 1003; image build arguments). Set them in `.env` to match the owner of `data/`
  and `secrets/unifi_api_key` if yours differ.
* **Settings:** all non-secret settings are in `.env` (schedule, baseline length, timeouts,
  UniFi URL). See `.env.example` for comments.
* **No authentication:** the website and API are open to anyone who can reach the container's
  address. Keep it on a trusted LAN or VLAN (see [SECURITY.md](SECURITY.md)).

## Daily use

* Open the website: latest values, NGA verdict, charts (time series, rest-of-network,
  per-day box plots), and every test with its status.
* **Settings** (on the website): your name, provider, technology, and advertised /
  commonly-available speeds. They fill the header of the Excel form.
  * **Other-traffic limit (Mbit/s):** a test where the other devices used more than this
    in the 60 s before the test (download or upload) is left out of the website charts,
    the statistics and everything on sheet 1 of the Excel export. It stays in the table
    on the website (badge *excluded*) and on the Log sheet. Empty = off; a decimal comma
    or point is accepted. Optional checkbox: apply the limit to the during-test traffic
    as well.
  * The limit is applied when the page or the export is generated, so changing it
    re-evaluates all past tests at once; nothing in `measurements.json` changes.
* **Unreliable UniFi data:** a test whose UniFi check is `nok` before **or** during the
  test is always left out the same way, with or without a limit. A test without any
  UniFi data (router not reachable) is counted.
* **Run test now:** a manual extra test. It goes into the Log sheet but not into the
  time-slot table. It is refused within 8 minutes of a scheduled test.
* **Download Excel**, for the assignment upload:
  * **Parametry_pripojky:** the form's header, an *Vyhodnocení* block (mean, median,
    min/max, 5th/95th percentile, Up/Dw ratio, NGA category on means and on the 5th
    percentile), then three blocks: Downstream, Upstream, RTT.
    * Each block has the time slots as rows and one column per day, with averages and a
      colour scale.
    * Each block has a native Excel box & whisker chart (one box per day). These need
      Excel 2016+ or Excel Online; LibreOffice shows only a placeholder.
    * A grey cell is a failed test; the reason is in its comment.
    * A purple cell is a left-out test (UniFi `nok`, or other traffic above the limit);
      its values and the reason are in the comment, and it counts in no average,
      statistic or box plot.
  * **Log:** one row per test, with every detail, including the UniFi figures and the
    nettest result link. The columns *UniFi před testem* / *UniFi během testu* hold the
    automatic `ok` / `nok`; `nok` values are greyed out and *Důvod nok (UniFi)* says why.
    *Započítáno na 1. listu* is `ano` / `ne` for every row, and *Důvod vyřazení* says why
    a row is not on sheet 1 (UniFi nok, the limit, a manual or a failed test).
  * The first sheet shows no during-test traffic, only the note that the before-test
    figure is on the Log sheet.
* **Download JSON:** the raw `measurements.json`.

## Operations

```bash
docker logs -f tsi-speedtest                                   # one line per run: dw / up / rtt / other traffic
docker compose ps                                              # health
docker compose run --rm speedtest python -m speedtest.spike    # live diagnostics: UniFi fields + one real test
docker compose down                                            # stop logging (data stays in ./data)
```

* **Stopping during a test** saves the record as `aborted`.
* **Container restarts** keep everything; the next run is simply the next xx:55 slot.
* **A failed test** has a screenshot in `data/artifacts/<id>-<attempt>.png`, linked from
  the website.

## Responsible use

nettest.cz is a public service of the Czech Telecommunication Office (ČTÚ). This tool drives its
normal web test, 12 times a day by default. Please check the service's terms of use before you
run it, and do not shorten the interval without a good reason. On a shared or NAT'd connection
(a dorm, an office) the results reflect everyone's usage, not only yours.

## Development

```bash
docker build --target dev -t tsi-speedtest:dev app/
docker run --rm -v "$PWD/app:/app" -w /app tsi-speedtest:dev python -m pytest -q    # all tests
docker build --target test app/                                                    # same, baked in
cd app && python3 -m tests.dev_mock_server 8099                                    # UI with fake data
```

* Code: `app/speedtest/`.
  * `runner.py`: one run.
  * `nettest.py` / `nettest_parse.py`: the browser automation and parsing.
  * `unifi.py` / `netmon.py`: the UniFi client and traffic alignment.
  * `excel/`: the workbook and the injected box-plot charts.
  * `api.py`, `main.py`: the web app.
* Frontend: `app/static/` (plain JS + vendored ECharts 5.6.0).
* Data schema and API: [docs/CONTRACT.md](docs/CONTRACT.md).
* Example export with 14 days of fake data and an other-traffic limit of 7 Mb/s (purple cells: limit or UniFi nok): [docs/example_export.xlsx](docs/example_export.xlsx).
* The Excel layout follows the course form `Mereni_bezne_rychlosti.xlsx`, which belongs to the
  course and is not part of this repository.

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to contribute and [CHANGELOG.md](CHANGELOG.md) for
the release history.

## License

[MIT](LICENSE). Third-party components are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
