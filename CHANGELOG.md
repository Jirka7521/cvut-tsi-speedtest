# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-11-30

First public release.

### Added

- Scheduled nettest.cz (ČTÚ NetTest) measurements in headless Chromium, every 2 hours at
  xx:55 by default, with one retry and a screenshot of every failed attempt.
- UniFi gateway context: traffic of the rest of the network in the 60 s before each test, with
  an automatic `ok` / `nok` reliability verdict (`app/speedtest/quality.py`).
- JSON storage (`data/measurements.json`) with raw captures, and an automatic re-check of old
  records whenever the reliability rules change.
- Web UI with the latest values, NGA verdict, time-series, rest-of-network and per-day
  box-plot charts, run-now button and an optional other-traffic limit.
- Excel export in the layout of the course form, with native box-and-whisker charts.
- Hardened Docker image and Compose file (read-only filesystem, no capabilities, non-root
  user, health check) and scripts to create the macvlan network on a VLAN.
- Test suite (pytest) and continuous integration on GitHub Actions.
