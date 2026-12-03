#!/bin/sh
set -eu

environment_id() {
    descriptor=$(curl -q --fail --silent --show-error --globoff --max-time 8 \
        --proto '=http,https' "$@") || return 1
    printf '%s\n' "$descriptor" | jq -er '.environmentId | strings | select(length > 0)'
}

endpoint=/.well-known/t3/environment
if ! local_id=$(environment_id --noproxy '*' "http://127.0.0.1:${T3CODE_PORT:-3773}$endpoint"); then
    echo "Local T3 did not return an environment ID. Check docker compose logs t3." >&2
    exit 1
fi

if [ -z "${T3_HEALTH_REMOTE_URL:-}" ]; then
    echo "Set T3_HEALTH_REMOTE_URL in .env to this server's T3 Connect or Tailscale URL." >&2
    exit 1
fi

if ! remote_id=$(environment_id -- "${T3_HEALTH_REMOTE_URL%/}$endpoint"); then
    echo "The remote route did not return a T3 environment ID. Check the URL and tunnel." >&2
    exit 1
fi

if [ "$local_id" != "$remote_id" ]; then
    echo "The remote route points to a different T3 environment. Check T3_HEALTH_REMOTE_URL." >&2
    exit 1
fi

echo "Local T3 and the remote route are reachable."
