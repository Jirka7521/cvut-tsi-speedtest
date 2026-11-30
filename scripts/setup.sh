#!/usr/bin/env bash
# One-time (and idempotent) setup: data dir, .env, secrets dir, Docker network on VLAN 133.
set -euo pipefail
cd "$(dirname "$0")/.."

mkdir -p data
chmod 750 data
[ -f .env ] || { cp .env.example .env; echo "created .env from .env.example"; }

mkdir -p secrets
chmod 700 secrets
if [ ! -s secrets/unifi_api_key ]; then
	echo "NOTE: secrets/unifi_api_key is missing or empty -- UniFi data will be skipped until you add it:"
	echo "      printf '%s\n' 'YOUR_KEY' > secrets/unifi_api_key && chmod 600 secrets/unifi_api_key"
	[ -e secrets/unifi_api_key ] || : > secrets/unifi_api_key
fi
# The container runs as uid 1000 (same as the host user), so 600 is enough.
chmod 600 secrets/unifi_api_key

./scripts/create-network.sh
echo
echo "Next: docker compose up -d --build   then open http://$(grep -E '^SPEEDTEST_IP=' .env | cut -d= -f2)/"
