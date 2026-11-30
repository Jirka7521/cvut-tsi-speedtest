# Contributing

Thanks for your interest! Bug reports, fixes and small improvements are welcome. For anything
larger, please open an issue first so we can agree on the approach.

## Ground rules

* **Never commit secrets or measurement data.** `.env`, `secrets/` and `data/` are git-ignored;
  keep it that way. Do not paste UniFi API keys, public IPs or router details into issues or
  pull requests either.
* Keep pull requests small and focused, and add or update tests for behaviour you change.
* The test suite must pass (CI runs it on every pull request).
* Issues and pull requests may be written in English or Czech.

## Development setup

The quickest way is the dev image from the Dockerfile; it needs no browser and no network
access to nettest.cz or a router:

```bash
docker build --target dev -t tsi-speedtest:dev app/
docker run --rm -v "$PWD/app:/app" -w /app tsi-speedtest:dev python -m pytest -q
```

Or with a local virtual environment (Python 3.12):

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r app/requirements.txt -r app/requirements-dev.txt
cd app && python -m pytest -q
```

To click through the web UI with fake data (no router, no real test):

```bash
cd app && python3 -m tests.dev_mock_server 8099
```

## Code layout

| Path | What it is |
|---|---|
| `app/speedtest/` | the Python package (scheduler, runner, nettest browser automation, UniFi client, Excel export, web API) |
| `app/speedtest/excel/` | workbook builder and the injected native box-and-whisker charts |
| `app/static/` | the web UI (plain JavaScript, vendored ECharts) |
| `app/tests/` | pytest suite and fixtures (fake data only) |
| `docs/CONTRACT.md` | data schema and HTTP API reference |
| `scripts/` | host setup (Docker macvlan network, `.env`, secrets placeholder) |

Behaviour that changes the stored data or the HTTP API should be reflected in
[docs/CONTRACT.md](docs/CONTRACT.md).

## Pull requests

1. Fork the repository and create a branch from `main`.
2. Make your change, with tests.
3. Run the test suite (see above).
4. Open a pull request and describe what changed and why.

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).
