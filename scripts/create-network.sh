#!/usr/bin/env bash
# Creates the Docker macvlan network the speed-test container pins its address on:
#
#   speedTest   VLAN 133   192.168.133.0/24 (gateway .1)   tsi-speedtest .2
#
# Same pattern as serverStatusPage/create-networks.sh: the tagged sub-interface
# (eth0.133) does not need to exist -- Docker's macvlan driver creates it from the
# dotted parent name and recreates it whenever the daemon starts, so no netplan
# change is needed. An existing network is verified (driver, subnet, parent).
#
#   ./scripts/create-network.sh            # parent interface auto-detected
#   PARENT=eth0 ./scripts/create-network.sh
set -euo pipefail

NAME="${NAME:-speedTest}"
VLAN="${VLAN:-133}"

die() { printf 'create-network: %s\n' "$*" >&2; exit 1; }
info() { printf '  %s\n' "$*"; }

command -v docker >/dev/null 2>&1 || die "docker is not installed"
docker info >/dev/null 2>&1 \
	|| die "cannot talk to the Docker daemon -- run as root or as a member of the docker group"

PARENT="${PARENT:-$(ip -4 route show default 2>/dev/null | awk '/default/ {print $5; exit}')}"
[ -n "${PARENT:-}" ] || die "could not detect the parent interface -- set PARENT=<iface>"
[ -e "/sys/class/net/$PARENT" ] || die "parent interface '$PARENT' does not exist"
[ "$(cat "/sys/class/net/$PARENT/operstate" 2>/dev/null)" = up ] \
	|| die "parent interface '$PARENT' is not up"

iface="$PARENT.$VLAN"
subnet="192.168.$VLAN.0/24"
gateway="192.168.$VLAN.1"
printf '%s (VLAN %s, %s on %s)\n' "$NAME" "$VLAN" "$subnet" "$iface"

if docker network inspect "$NAME" >/dev/null 2>&1; then
	driver=$(docker network inspect "$NAME" --format '{{.Driver}}')
	got_subnet=$(docker network inspect "$NAME" --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}')
	got_parent=$(docker network inspect "$NAME" --format '{{index .Options "parent"}}')
	[ "$driver" = macvlan ] || die "network '$NAME' exists but is '$driver', not macvlan. Remove it: docker network rm $NAME"
	[ "$got_subnet" = "$subnet" ] || die "network '$NAME' has subnet '$got_subnet', expected '$subnet'. Remove it: docker network rm $NAME"
	[ "$got_parent" = "$iface" ] || die "network '$NAME' is on parent '$got_parent', expected '$iface'. Remove it: docker network rm $NAME"
	info "network $NAME already correct (macvlan on $iface)"
	exit 0
fi

# Docker allows one macvlan network per parent interface; name the holder if taken.
for other in $(docker network ls --filter driver=macvlan --format '{{.Name}}'); do
	if [ "$(docker network inspect "$other" --format '{{index .Options "parent"}}')" = "$iface" ]; then
		die "VLAN $VLAN ($iface) is already used by the Docker network '$other'"
	fi
done

info "creating network $NAME"
docker network create \
	--driver macvlan \
	--subnet "$subnet" \
	--gateway "$gateway" \
	--opt parent="$iface" \
	--label vlan="$VLAN" \
	--label project=CVUT_TSI_SpeedTest \
	"$NAME" >/dev/null \
	|| die "docker network create failed for $NAME"
info "done: $(docker network inspect "$NAME" --format '{{.Driver}} {{index .Options "parent"}} {{range .IPAM.Config}}{{.Subnet}} gw {{.Gateway}}{{end}}')"
