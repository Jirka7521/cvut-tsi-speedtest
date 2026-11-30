# Security policy

## Supported versions

Only the latest release (the `main` branch) receives fixes.

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private reporting
instead: open the repository's **Security** tab and choose **Report a vulnerability**
(<https://github.com/Jirka7521/cvut-tsi-speedtest/security/advisories/new>).

Include what you found, how to reproduce it and, if you can, a suggested fix. I will answer
as soon as I can; this is a hobby/student project, so please allow some time.

## Things to know when deploying

* **The web UI and API have no authentication.** The container is meant for a trusted LAN or
  VLAN. Do not expose port 80 to the internet; put it behind a VPN or an authenticating
  reverse proxy if you need remote access.
* **The UniFi API key** is read from `secrets/unifi_api_key` (a Docker secret). It is never
  written to logs, the JSON data or the Excel export. Create it with the minimum access you
  can and keep the file at mode `600`.
* **`data/`** holds your measurements, the public IP your provider assigned to you (as seen by
  nettest.cz) and a browser profile. Treat it as private, and review it before sharing a bug
  report or an export.
* The UniFi gateway uses a self-signed certificate by default, so `UNIFI_VERIFY_TLS=false`
  is the shipped default. Enable verification if your gateway has a trusted certificate.
