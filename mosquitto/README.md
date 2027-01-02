# Mosquitto MQTT broker

The broker the sticks send to. `entrypoint.sh` writes the configuration on every start from `.env`; changes in `mosquitto.conf` are lost.

## Who may connect

Compose binds MQTT to 127.0.0.1 by default. Local clients and services on
the internal Compose network can connect without credentials if MQTT_USERS
is empty. An external stick needs an explicit configuration, including
when upgrading a previous installation.

### Upgrading IDTelemetry devices

Use the IDMate receiver and broker with storage receipts first. The IDTelemetry
1.7.12 release saved credentials without sending them. Check for the private
route checkbox and receipt support in the new firmware. Old firmware cannot
sign in to this broker remotely. New firmware keeps rows pending on an old
receiver. Plan both updates together and test one device before migrating
the rest. Keep a backup of the current settings and any pending readings.

Plain MQTT carries the password in clear text. Use a protected route all
the way from the stick, for example an isolated LAN or a private APN with
routing to your VPN. A VPN on the server alone does not connect an LTE stick.
Leave LTE disabled if only the WiFi path is protected. Keep public ports closed.

1. Choose a private interface on the server and set MQTT_BIND to its IP address.
2. Reserve the first account for IDmate. Use a separate account for each
   stick, with the device name from its topic as username. For example,
   for tele/vw_id/data and tele/ev2/data use the following template.
   Replace every password with a different random value.

   ```env
   MQTT_BIND=192.0.2.10
   MQTT_USERS=app:<app-password>,vw_id:<first-password>,ev2:<second-password>
   ```

3. Apply the server configuration. Confirm the broker is healthy. Give each
   device its own username, password and matching prefix (for example
   `vw_id` and `tele/vw_id`). Device names allow 1–53 ASCII letters, digits,
   underscores, dots or hyphens. Use a random device password up to 63
   printable ASCII characters without spaces, comma, double quote or backslash.
4. Configure the identical AES key on both sides. Confirm the private network
   in the stick UI, copy the broker destination to each MQTT WiFi slot, save
   and restart the stick. Test the connection and subscriptions. Verify a new
   measurement in IDMate and a falling pending count on the stick. Check
   WiFi and LTE separately when using both.

On a non-loopback bind the broker refuses to start without both kinds of
accounts. IDmate reads the telemetry and writes device configurations and receipts.
Each stick may write only tele/<device>/data and read tele/<device>/cfg and tele/<device>/ack.
The healthcheck account is reserved. Names can contain letters, digits,
underscores, dots and hyphens. Passwords cannot contain commas. Use single
quotes in .env to protect special characters. On loopback, configured users
retain the previous access to all topics. To disable authentication return
to MQTT_BIND=127.0.0.1 first. Do not expose a loopback listener via another
port mapping or proxy.

## Storage receipts

The receiver subscribes to `tele/+/data` at QoS 1. After a successful
synchronous InfluxDB write, IDMate publishes the lowercase SHA-256 hex
digest of the exact encrypted frame to `tele/<device>/ack` at QoS 1
without retention. The digest correlates the response to one attempt.
Only the application account may publish it on the private listener.
The retained `cfg` topic is independent.

A timeout causes a retry from the stick. The random IV changes, but
measurement `v`, device tag `d` and timestamp stay the same. InfluxDB
updates that point on retry. Only QoS 1 or higher value messages get
receipts. Info, undecodable data, rejected timestamps, ignored secondary
sources and failed writes get none. If the oldest row remains pending,
check the AES key, device mapping, clock, active data source, bucket and
broker permissions before trying again. Monitor free buffer space.

## TLS

The broker itself speaks plain MQTT on port 1883 (`MQTT_PORT` outside, default 3005). The LTE stick cannot do MQTT over TLS; the content is protected by the AES key, the sign-in is not. Use a password that is used nowhere else.

For clients that can do TLS, put a TCP proxy with your certificate in front (Traefik, HAProxy, Nginx `stream`) or use a VPN to the home network.

## Files

```
mosquitto/
  entrypoint.sh     -- Writes the configuration and the users, then starts the broker
  mosquitto.conf    -- Written by entrypoint.sh
  README.md         -- This file
```
