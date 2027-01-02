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
ACCESS="allow_anonymous true"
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
    if "$REMOTE"; then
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
  if "$REMOTE"; then
    printf 'user healthcheck\ntopic read $SYS/broker/uptime\n' >> "$ACL_FILE"
    chmod 600 "$ACL_FILE"
    chown mosquitto:mosquitto "$ACL_FILE"
    ACCESS="$ACCESS
acl_file $ACL_FILE"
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

$ACCESS

listener 1883
protocol mqtt
EOF
echo ">>> mosquitto.conf generated ($MODE)"

# ── Fix permissions (volume may be owned by root; mosquitto runs as UID 1883)
chown -R mosquitto:mosquitto /mosquitto/data 2>/dev/null || true

exec mosquitto -c "$CONF_FILE"
