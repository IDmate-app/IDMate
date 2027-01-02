# Installation

[← README](../README.md)

IDmate runs as a Docker stack: **Triplog** (the web app), **InfluxDB** and **Mosquitto**. Images come from `ghcr.io`, nothing is built locally.

## Docker Compose

```bash
git clone https://github.com/IDmate-app/IDMate.git
cd IDMate
cp .env.example .env
nano .env
docker compose up -d
```

- Triplog: `http://your-host:3004`
- InfluxDB: `http://localhost:3001`, on the server itself only. IDmate does not need this port. `INFLUX_BIND=0.0.0.0` opens it to the home network.

> Set `INFLUX_PASS` and `INFLUX_TOKEN` **before** the first start, each with its own random value (`openssl rand -hex 32`). They are only read then.

**Still running with `change-me…` from an older template?** Open InfluxDB in the browser, change the password, create a new *All Access* token under *Load Data → API Tokens*, put it into `.env` as `INFLUX_TOKEN`, run `docker compose up -d` and, once IDmate shows data again, delete the old token.

Custom volume paths (e.g. Synology): copy `docker-compose.yml` to `docker-compose.local.yml`, change the volumes, start with `docker compose -f docker-compose.local.yml up -d`.

## Portainer

1. **Stacks → Add stack → Web editor**, name `idmate`
2. Paste [docker-compose.yml](../docker-compose.yml)
3. **Environment variables → Advanced mode**, paste and adjust:

```env
INFLUX_PORT=3001
INFLUX_USER=admin
INFLUX_PASS=<random value>
INFLUX_ORG=home
INFLUX_BUCKET=can-scan
INFLUX_TOKEN=<random value>
INFLUX_DEVICE=id7
TRIPLOG_PORT=3004
SECRET_KEY=
TRUST_PROXY=0
LANGUAGE=EN
TZ=Europe/Berlin
MQTT_BIND=127.0.0.1
MQTT_PORT=3005
MQTT_DATA_TOPIC=tele/+/data
MQTT_DOMAIN=localhost
MQTT_TLS=0
MQTT_TLS_HOST=
MQTT_TLS_PORT=3006
MQTT_TLS_BIND=127.0.0.1
MQTT_USERS=
MQTT_AES_KEY=
CHARGE_WEBHOOK_TOKEN=
```

4. Deploy the stack.

## First start

There are no default users. Open `http://your-host:3004/setup`; the wizard creates the admin account (password, optional 2FA). Passkeys can be added later in the profile.

## Keys and tokens

Generate them with a real random source — never ask a chatbot for a "random key":

```bash
openssl rand -hex 32        # MQTT_AES_KEY, SECRET_KEY
openssl rand -base64 32     # INFLUX_TOKEN, CHARGE_WEBHOOK_TOKEN
```

`MQTT_AES_KEY` must be the same in the IDTelemetry firmware.

## Environment variables

| Variable | Meaning | Default |
|---|---|---|
| `INFLUX_PORT` | InfluxDB port | 3001 |
| `INFLUX_BIND` | Address the InfluxDB port is open on; `0.0.0.0` = whole network | 127.0.0.1 |
| `INFLUX_USER` / `INFLUX_PASS` | InfluxDB admin | — |
| `INFLUX_ORG` / `INFLUX_BUCKET` | InfluxDB organisation / bucket | home / can-scan |
| `INFLUX_TOKEN` | InfluxDB API token | — |
| `INFLUX_DEVICE` | Default device tag | id7 |
| `TRIPLOG_PORT` | Web app port | 3004 |
| `SECRET_KEY` | Session secret, also encrypts invoice texts and tokens in the database. Set it and keep a copy: without it those settings have to be entered again. Empty = generated and stored in the database, next to what it protects | — |
| `TRUST_PROXY` | `1`: a reverse proxy is in front, the visitor's address and the protocol are taken from its `X-Forwarded-*` headers. `0`: the port is used directly and these headers are ignored, otherwise every visitor could claim any address and get around the sign-in lock per address | 0 |
| `LANGUAGE` | Server default `DE` / `EN` | DE |
| `TZ` | Time zone of trips and charges (IANA, e.g. `Europe/Helsinki`) | Europe/Berlin |
| `MQTT_BIND` | Local by default. For LAN or VPN use the private interface IP and configure MQTT_USERS first | 127.0.0.1 |
| `MQTT_PORT` | Mosquitto port | 3005 |
| `MQTT_DATA_TOPIC` | Telemetry topic | `tele/+/data` |
| `MQTT_USERS` | Sign-in at the broker, `app:password,device:password`. Required for an external stick ([details](../mosquitto/README.md)) | empty |
| `MQTT_AES_KEY` | 32-byte hex key, same as the stick | — |
| `MQTT_TLS` / `MQTT_DOMAIN` | TLS to the broker / cert host name | 0 / localhost |
| `MQTT_TLS_HOST` / `MQTT_TLS_PORT` / `MQTT_TLS_BIND` | Second listener with TLS for Mate: server name, outside port, address ([guide, German](mate-zweite-quelle.md)) | empty (off) / 3006 / 127.0.0.1 |
| `CHARGE_WEBHOOK_TOKEN` | Token for the Home Assistant webhook | empty = no auth |
| `ROUNDTRIP_URL` | Use a [Roundtrip](https://github.com/TheInGoF/roundtrip) world map instead of public tiles | empty |
| `ENABLE_DEBUG` | Debug routes (`/debug`, `/mqtt-monitor`): 1 only while you need them | 0 |

## Updates

| Tag | Use |
|---|---|
| `1` | recommended |
| `1.2` | patches only |
| `1.2.3` | exact version |
| `latest` | newest release |
| `beta` | test builds — newer, less tested |

```bash
docker compose pull && docker compose up -d
```

The container starts as root once to hand its data over to an unprivileged user and then runs as that user; where a volume does not allow it, the log says so (`running as root`) and it runs as root. Set TRUST_PROXY=1 only behind a trusted reverse proxy that replaces forwarded headers and blocks direct access to the app port. Before upgrading with an external stick, configure [MQTT accounts and the private interface](../mosquitto/README.md).

Database migrations run by themselves on start. Images: `linux/amd64`, `linux/arm64`.

## Backup and restore

Volumes: `triplog-data`, `influxdb-data`, `influxdb-config`, `mosquitto-data`, `mosquitto-certs`.

```bash
mkdir -p backup && cd backup
for v in triplog-data influxdb-data influxdb-config mosquitto-data mosquitto-certs; do
  docker run --rm -v idmate_${v}:/src -v "$PWD":/dst alpine tar czf /dst/${v}-$(date +%F).tar.gz -C /src .
done
```

Restore:

```bash
docker compose down
for v in triplog-data influxdb-data influxdb-config mosquitto-data mosquitto-certs; do
  docker volume create idmate_${v}
  docker run --rm -v idmate_${v}:/dst -v "$PWD":/src alpine tar xzf /src/${v}-YYYY-MM-DD.tar.gz -C /dst
done
docker compose up -d
```

`idmate_` is the Compose project name — check with `docker volume ls`.

Next: [Setup guide](HOW-TO-SETUP.md) for MQTT, remote access and the first vehicle.
