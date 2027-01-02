#!/bin/sh
# The app needs no root. The data of earlier versions belongs to root: what the app writes is handed over to the user
# "app", then root is dropped. That happens only if "app" can really work with it — a file of its own, every file it
# keeps, the database in write mode. Otherwise (volume without owners, missing capabilities) the app runs as root, with a warning:
# a server that starts matters more.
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
    if [ "$(realpath -m "$DATA")" = / ]; then        # never hand over the root folder
        echo "[start] WARN: running as root, DB_PATH needs a data directory of its own" >&2
        exec "$@"
    fi
    mkdir -p "$DATA"
    own_files ! -user app -exec chown -h app:app {} + 2>/dev/null
    if why=$(works 2>&1); then
        export HOME=/home/app
        exec setpriv --reuid=app --regid=app --init-groups "$@"
    fi
    echo "[start] WARN: running as root, the user 'app' cannot work in $DATA: $(echo "$why" | tail -n 1)" >&2
fi
exec "$@"
