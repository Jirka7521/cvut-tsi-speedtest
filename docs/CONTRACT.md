# Internal contract: data schema and HTTP API

This is the reference the modules (and anyone extending them) code against.

## `data/measurements.json`

```json
{ "schema_version": 1, "records": [Record, ...] }
```

**Record**

| field | type | notes |
|---|---|---|
| `id` | str | `YYYYMMDDTHHMMSS-xxxx` (local start time + random hex) |
| `trigger` | `"scheduled"` \| `"manual"` | manual = "Run test now" button |
| `slot_date` | `"YYYY-MM-DD"` \| null | scheduled only (local date of the slot) |
| `slot_time` | `"HH:MM"` \| null | scheduled only, e.g. `"14:55"` |
| `started_at` / `finished_at` | ISO 8601 with offset | Europe/Prague local time |
| `status` | `"ok"` \| `"failed"` \| `"aborted"` | `running` only while in progress (never persisted by design, but tolerate it) |
| `attempts` | `[{started_at, error, screenshot}]` | `screenshot` is a path relative to `data/` (`artifacts/<id>-<n>.png`) or null |
| `result` | object \| null | null unless status is ok |
| `result.download_mbps` / `upload_mbps` | float | Mbit/s |
| `result.ping_median_ms` | float | the RTT used everywhere |
| `result.ping_min_ms`, `jitter_ms`, `loss_pct` | float \| null | optional |
| `result.server`, `client_ip`, `provider` | str \| null | |
| `result.test_uuid`, `open_test_uuid`, `result_url` | str \| null | `result_url` = public nettest.cz result page |
| `result.source` | str | where the numbers came from (`result_request`, `testresult`, `opentests`, `dom`) |
| `env` | `{browser_version, user_agent, cpu_avg_pct, cpu_max_core_pct}` | measurement conditions |
| `network` | object | UniFi context, see below |

**network**

| field | type | notes |
|---|---|---|
| `ok` | bool | false when UniFi was not configured / unreachable |
| `error` | str \| null | |
| `gateway` | `{id, name, model}` \| null | |
| `clients_total` | int \| null | clients connected to the site at test time |
| `heartbeat_s` | float \| null | observed gateway statistics interval |
| `baseline` | Window \| null | the 60 s **before** the test — the main "rest of network" indicator |
| `during` | Window \| null | the test itself (other = WAN − this container); usually `nok` |
| `quality_version` | int | version of the reliability rules that judged the windows (`speedtest/quality.py`) |

**Window**: `{wan_dw_mbps, wan_up_mbps, self_dw_mbps, self_up_mbps, other_dw_mbps, other_up_mbps, coverage (0..1), samples (int), excluded (int), verdict ("ok"|"nok"), reasons ([str]), low_confidence (bool)}`
(all rates Mbit/s; `other_* = max(0, wan_* − self_*)`).

* `verdict` is the automatic reliability check (`speedtest/quality.py`); `low_confidence` = `verdict == "nok"`.
* `reasons`: `no_wan_rate`, `low_coverage` (baseline < 50 %, during < 90 % covered by router
  intervals), `few_samples` (< 2 router intervals). (`wan_below_own` and `mismatched` existed
  in `quality_version` 1 only; the re-check removes them.)
* `excluded` (baseline only): router intervals left out because this container was already
  sending (> 0.1 Mb/s), i.e. the start of the test.
* At startup every record judged by an older `quality_version` (or never) is re-checked from
  `data/raw/<id>.json` with the same code (fallback: the stored summary); a copy
  `measurements.json.bak-recheck-<ts>` is written first. Manual, only while the logger is stopped (two
  writers would overwrite each other): `docker compose stop` →
  `docker compose run --rm speedtest python -m speedtest.recheck --force` → `docker compose start`.

Example data: `python -m speedtest.demo 14` (module `speedtest/demo.py`), fixture
`app/tests/fixtures/sample_measurements.json`.

## `data/settings.json`

`{name, provider, technology, advertised_up_mbps, advertised_down_mbps, bdr_up_mbps, bdr_down_mbps, netmeter_url, other_limit_mbps, other_limit_during}`
(numbers may be null). Defaults and validation: `speedtest/store.py`.

* `speedtest.stats.exclusion()` leaves an ok test out of the evaluation when
  * the UniFi verdict of `network.baseline` or `network.during` is `nok` (always), or
  * `other_limit_mbps` is set (null = off) and `network.baseline.other_dw_mbps` or
    `other_up_mbps` (with `other_limit_during` also `network.during.*`) is above it.
  Left-out tests are `"excluded"` cells in `stats.pivot()` (`counted_ids` = records whose values
  are in the cells), are missing from every statistic, box plot and chart, and appear only in
  the table / Log sheet. Applied at read time; records are not changed. Numbers may be sent as
  text with a decimal comma.

## HTTP API (FastAPI, port 80)

| method & path | response |
|---|---|
| `GET /healthz` | `{"ok": true}` — process alive only |
| `GET /api/status` | `{now, running, phase, current_id, next_run, next_slot, manual_allowed, manual_block_reason, last_record_id, version, unifi_configured, slot_times}` — `phase` ∈ `null, "baseline", "testing", "retry_wait", "post", "saving"`; times ISO with offset |
| `GET /api/measurements` | `{"records": [Record...]}` sorted by `started_at` ascending; each record also carries `excluded`: `null` or `{nok: ["baseline"|"during"], limit_mbps, hits: [{window, direction, other_mbps}]}` (current settings) |
| `GET /api/summary` | `speedtest.stats.overview()` output: `{slot_times, days, overall:{download,upload,ping: {n,mean,median,min,max,p5,p95}}, nga:{mean,p5: {category, ratio, ratio_ok, down, up}}, per_day:[{date, download|upload|ping: box|null}], counts:{total, scheduled, ok, failed, manual, excluded, complete_days}, other_limit:{limit_mbps, during}}` where box = `{n,min,max,q1,median,q3,mean,whisker_low,whisker_high,outliers}` |
| `POST /api/run` | `202 {"accepted": true, "id": ...}` or `409 {"detail": "reason"}` |
| `GET /api/settings` | settings object |
| `PUT /api/settings` | body = partial settings; returns saved settings; `422 {"detail": ...}` on invalid input |
| `GET /export.xlsx` | the workbook (`Mereni_bezne_rychlosti_YYYY-MM-DD.xlsx`) |
| `GET /export.json` | the raw measurements.json content as a download |
| `GET /artifacts/{name}` | failure screenshots (png) |
| `GET /` and `/static/*` | the website |
