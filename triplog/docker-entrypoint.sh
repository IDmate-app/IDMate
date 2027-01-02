#!/bin/sh
# The app needs no root. Data of earlier versions belongs to root: it is handed over once, then root is dropped.
# Where that is not possible (read-only or network volumes, missing capabilities) the app starts as before.
set -e
DATA=$(dirname "${DB_PATH:-/data/triplog.db}")

as_app() {
    setpriv --reuid=app --regid=app --init-groups "$@"
}

if [ "$(id -u)" = 0 ]; then
    mkdir -p "$DATA"
    find "$DATA" ! -user app -exec chown -h app:app {} + 2>/dev/null || true
    if as_app sh -c 'cd "$1" && t=$(mktemp ./.write-XXXXXX) && rm "$t" && ! find . ! -user app | grep -q .' - "$DATA" 2>/dev/null; then
        export HOME=/home/app
        exec setpriv --reuid=app --regid=app --init-groups "$@"
    fi
    echo "[start] WARN: $DATA cannot be handed over to the user 'app', running as root" >&2
fi
exec "$@"
