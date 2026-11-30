# secrets/

`unifi_api_key` — one line containing the UniFi Integration API key
(UniFi Network → Settings → Control Plane → Integrations → Create API key).

```bash
printf '%s\n' 'PASTE_KEY_HERE' > secrets/unifi_api_key
chmod 600 secrets/unifi_api_key   # container runs as uid 1000 = owner
```

The file is mounted into the container as a Docker secret (`/run/secrets/unifi_api_key`)
and is never written to logs, the JSON data or the Excel export. Git ignores everything here
except this README.
