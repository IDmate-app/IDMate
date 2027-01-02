#!/bin/sh
# The app needs no root. The data of earlier versions belongs to root: what the app writes is handed over to the user
# "app", then root is dropped. That happens only if "app" can really work with it — a file of its own, every file it
# keeps, the database in write mode. Stop on failure so a broken volume never leaves the server running as root.
DB="${DB_PATH:-/data/triplog.db}"
DATA=$(dirname "$DB")

# own_files [condition for find]
own_files() {
    find "$DATA" "$DB" "$DB-wal" "$DB-shm" "$DB-journal" "$DATA"/ferries.geojson* -maxdepth 0 "$@"
    find "$DATA/media" "$DATA/diagnose" "$@"
}

as_app() {
    HOME=/home/app setpriv --reuid=app --regid=app --init-groups "$@"
}

works() {
    as_app sh -c 't=$(mktemp "$1/.write-XXXXXX") && rm "$t"' - "$DATA" || return 1
    own_files 2>/dev/null | as_app sh -c 'while IFS= read -r f; do [ -w "$f" ] && [ -r "$f" ] || { echo "not writable: $f"; exit 1; }; done' || return 1
    [ ! -e "$DB" ] || as_app python -c '
import sqlite3, sys
db = sqlite3.connect(sys.argv[1], timeout=10, isolation_level=None)
db.execute("PRAGMA journal_mode=WAL")
db.execute("BEGIN IMMEDIATE")
db.execute("CREATE TABLE _start_check (x)")
db.execute("ROLLBACK")' "$DB"
}

if [ "$(id -u)" = 0 ]; then
    if [ "$(realpath -m "$DATA")" = / ]; then
        echo "[start] DB_PATH needs a dedicated data directory" >&2
        exit 1
    fi
    mkdir -p "$DATA"
    own_files ! -user app -exec chown -h app:app {} + 2>/dev/null
    if why=$(works 2>&1); then
        export HOME=/home/app
        exec setpriv --reuid=app --regid=app --init-groups "$@"
    fi
    echo "[start] refusing to run as root, the user 'app' cannot work in $DATA: $(echo "$why" | tail -n 1)" >&2
    exit 1
fi
exec "$@"
