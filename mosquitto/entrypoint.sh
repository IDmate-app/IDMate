#!/bin/sh
set -e

CONF_FILE="/mosquitto/config/mosquitto.conf"
PASSWD_FILE="/mosquitto/passwd"          # inside the container, written again on every start
HEALTH_FILE="/tmp/health.args"           # sign-in of the health check (docker-compose.yml)

# ── Users: MQTT_USERS=name:password,name:password ────────────
# Set: every client has to sign in. Empty: anyone who reaches the port may read and send.
ACL_FILE="/mosquitto/acl"
rm -f "$PASSWD_FILE" "$HEALTH_FILE" "$ACL_FILE"
REMOTE=false
if [ "${MQTT_BIND:-127.0.0.1}" != 127.0.0.1 ]; then
  REMOTE=true
  case "${MQTT_USERS:-}" in
    *,?*) ;;
    *) echo ">>> MQTT_USERS: remote access requires an app account followed by a device account" >&2; exit 1 ;;
  esac
fi
# A second listener with TLS, for senders that can do it (README.md). Its users need an account and get only their own topics,
# whatever the plain listener allows: both sides have settings of their own.
TLS=false
CERTS="/mosquitto/certs"
TLS_DIR="/mosquitto/tls"                 # inside the container, copied again on every start
rm -rf "$TLS_DIR"
if [ -n "${MQTT_TLS_HOST:-}" ]; then
  TLS=true
  case "${MQTT_USERS:-}" in
    *,?*) ;;
    *) echo ">>> MQTT_TLS_HOST: TLS requires MQTT_USERS with an app account followed by a device account" >&2; exit 1 ;;
  esac
  if [ ! -s "$CERTS/server.crt" ] || [ ! -s "$CERTS/server.key" ]; then
    echo ">>> MQTT_TLS_HOST: server.crt or server.key missing, create them with: docker compose run --rm mqtt-cert" >&2
    exit 1
  fi
  mkdir -p "$TLS_DIR"
  cp "$CERTS/server.crt" "$CERTS/server.key" "$TLS_DIR/"
  chmod 700 "$TLS_DIR"; chmod 600 "$TLS_DIR/server.key"
  chown -R mosquitto:mosquitto "$TLS_DIR" 2>/dev/null || true
fi
ACCESS="allow_anonymous true"
TLS_ACCESS=""
MODE="anonymous, do not open this port to the internet"
if [ -n "${MQTT_USERS:-}" ]; then
  umask 077
  : > "$PASSWD_FILE"
  case "$MQTT_USERS" in
    *,|,*|*,,*) echo ">>> MQTT_USERS: empty account" >&2; exit 1 ;;
  esac
  names=","
  set -f; OLD_IFS="$IFS"; IFS=','
  for pair in $MQTT_USERS; do
    name="${pair%%:*}"; pass="${pair#*:}"
    if [ -z "$name" ] || [ -z "$pass" ] || [ "$pair" = "$name" ]; then
      echo ">>> MQTT_USERS: expected name:password,name:password (passwords without a comma)" >&2
      exit 1
    fi
    case "$name" in
      healthcheck|*[!a-zA-Z0-9_.-]*) echo ">>> MQTT_USERS: invalid or reserved user" >&2; exit 1 ;;
    esac
    case "$names" in
      *,"$name",*) echo ">>> MQTT_USERS: duplicate account" >&2; exit 1 ;;
    esac
    if "$REMOTE" || "$TLS"; then
      if [ "$names" = "," ]; then
        printf 'user %s\ntopic read #\ntopic write tele/+/cfg\ntopic write tele/+/ack\n' "$name" > "$ACL_FILE"
      else
        printf 'user %s\ntopic write tele/%s/data\ntopic read tele/%s/cfg\ntopic read tele/%s/ack\n' "$name" "$name" "$name" "$name" >> "$ACL_FILE"
      fi
    fi
    names="$names$name,"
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
  if "$REMOTE" || "$TLS"; then
    printf 'user healthcheck\ntopic read $SYS/broker/uptime\n' >> "$ACL_FILE"
    chmod 600 "$ACL_FILE"
    chown mosquitto:mosquitto "$ACL_FILE"
    TLS_ACCESS="$ACCESS
acl_file $ACL_FILE"
    if "$REMOTE"; then ACCESS="$TLS_ACCESS"; fi
  fi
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

EOF
if "$TLS"; then
  cat >> "$CONF_FILE" <<EOF
per_listener_settings true

listener 1883
protocol mqtt
$ACCESS

listener 8883
protocol mqtt
certfile $TLS_DIR/server.crt
keyfile $TLS_DIR/server.key
tls_version tlsv1.2
$TLS_ACCESS
EOF
  MODE="$MODE, TLS on 8883"
else
  cat >> "$CONF_FILE" <<EOF
$ACCESS

listener 1883
protocol mqtt
EOF
fi
echo ">>> mosquitto.conf generated ($MODE)"

# ── Fix permissions (volume may be owned by root; mosquitto runs as UID 1883)
chown -R mosquitto:mosquitto /mosquitto/data 2>/dev/null || true

exec mosquitto -c "$CONF_FILE"
