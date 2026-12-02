#!/bin/sh
set -eu

host=${PILOT_CANONICAL_HOST:-}
cidr=${PILOT_CLIENT_CIDR:-}
case "$host:$cidr" in
    *[!a-z0-9./:-]*) echo 'Pilot ingress settings contain invalid characters.' >&2; exit 1 ;;
esac
if [ "${#host}" -gt 253 ] || ! printf '%s\n' "$host" |
    grep -Eq '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$'; then
    echo 'Pilot ingress requires an exact DNS hostname.' >&2
    exit 1
fi
case "$host" in
    localhost.*|*.localhost) echo 'Pilot ingress requires a private DNS hostname.' >&2; exit 1 ;;
esac
if ! printf '%s\n' "$cidr" | awk -F '[./]' '
    NF != 5 { exit 1 }
    {
        for (i = 1; i <= 5; i++)
            if ($i !~ /^(0|[1-9][0-9]?[0-9]?)$/ || $i > 255) exit 1
        if ($5 > 32) exit 1
        if (!($1 == 10 && $5 >= 8 || $1 == 172 && $2 >= 16 && $2 <= 31 && $5 >= 12 ||
              $1 == 192 && $2 == 168 && $5 >= 16)) exit 1
        address = $1 * 16777216 + $2 * 65536 + $3 * 256 + $4
        if (address % (2 ^ (32 - $5))) exit 1
    }'; then
    echo 'Pilot ingress requires an exact RFC1918 IPv4 client network.' >&2
    exit 1
fi
envsubst '${PILOT_CANONICAL_HOST} ${PILOT_CLIENT_CIDR}' \
    < /etc/nginx/pilot.conf.template > /etc/nginx/conf.d/pilot.conf
exec nginx -g 'daemon off;'
