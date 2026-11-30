# Third-party notices

The project itself is released under the [MIT License](LICENSE). It includes or uses the
following third-party software, each under its own license.

## Included in this repository

### Apache ECharts 5.6.0

* File: `app/static/vendor/echarts.min.js` (the upstream minified build, which also bundles
  ZRender)
* Source: <https://github.com/apache/echarts>
* License: Apache License 2.0, copy in
  [`app/static/vendor/LICENSE-echarts.txt`](app/static/vendor/LICENSE-echarts.txt). The file keeps
  its upstream license header. Apache ECharts is a project of The Apache Software Foundation;
  see the `LICENSE` and `NOTICE` files in the upstream repository for the terms of the
  components bundled in the build.

## Installed when the Docker image is built (not stored here)

* Python packages listed in [`app/requirements.txt`](app/requirements.txt) and
  [`app/requirements-dev.txt`](app/requirements-dev.txt) (FastAPI, Uvicorn, APScheduler, HTTPX,
  openpyxl, lxml, Playwright, pytest, …), each under its own license.
* Chromium (headless shell), downloaded by Playwright during `docker build`.
* The `python:3.12-slim-bookworm` base image and the Debian packages it installs.

## Services

This project is not affiliated with, endorsed by or sponsored by the Czech Technical
University in Prague (ČVUT), the Czech Telecommunication Office (ČTÚ) or Ubiquiti Inc.
"nettest.cz" / NetTest is a service of ČTÚ; "UniFi" and "UDR7" are trademarks of Ubiquiti Inc.
