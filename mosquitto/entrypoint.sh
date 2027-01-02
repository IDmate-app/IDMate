#!/bin/sh
set -e

CONF_FILE="/mosquitto/config/mosquitto.conf"
PASSWD_FILE="/mosquitto/passwd"          # inside the container, written again on every start
HEALTH_FILE="/tmp/health.args"           # sign-in of the health check (docker-compose.yml)

# ── Users: MQTT_USERS=name:password,name:password ────────────
# Set: every client has to sign in. Empty: anyone who reaches the port may read and send.
rm -f "$PASSWD_FILE" "$HEALTH_FILE"
ACCESS="allow_anonymous true"
MODE="anonymous, do not open this port to the internet"
if [ -n "${MQTT_USERS:-}" ]; then
  umask 077
  : > "$PASSWD_FILE"
  set -f; OLD_IFS="$IFS"; IFS=','
  for pair in $MQTT_USERS; do
    name="${pair%%:*}"; pass="${pair#*:}"
    if [ -z "$name" ] || [ -z "$pass" ] || [ "$pair" = "$name" ]; then
      echo ">>> MQTT_USERS: expected name:password,name:password (passwords without a comma)" >&2
      exit 1
    fi
    mosquitto_passwd -b "$PASSWD_FILE" "$name" "$pass"
  done
  IFS="$OLD_IFS"; set +f
  HEALTH_PASS="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  mosquitto_passwd -b "$PASSWD_FILE" healthcheck "$HEALTH_PASS"
  echo "-u healthcheck -P $HEALTH_PASS" > "$HEALTH_FILE"
  chown mosquitto:mosquitto "$PASSWD_FILE" 2>/dev/null || true
  umask 022
  ACCESS="allow_anonymous false
password_file $PASSWD_FILE"
  MODE="users from MQTT_USERS"
fi

# ── Generate config ──────────────────────────────────────────
cat > "$CONF_FILE" <<EOF
# Written by entrypoint.sh on every start, changes here are lost.
log_dest stdout
log_type error
log_type warning
log_type notice

persistence true
persistence_location /mosquitto/data/

$ACCESS

listener 1883
protocol mqtt
EOF
echo ">>> mosquitto.conf generated ($MODE)"

# ── Fix permissions (volume may be owned by root; mosquitto runs as UID 1883)
chown -R mosquitto:mosquitto /mosquitto/data 2>/dev/null || true

exec mosquitto -c "$CONF_FILE"
