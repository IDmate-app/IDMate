# Mosquitto MQTT broker

The broker the sticks send to. `entrypoint.sh` writes the configuration on every start from `.env`; changes in `mosquitto.conf` are lost.

## Who may connect

Compose binds MQTT to 127.0.0.1 by default. Local clients and services on
the internal Compose network can connect without credentials if MQTT_USERS
is empty. An external stick needs an explicit configuration, including
when upgrading a previous installation.

1. Choose a private interface on the server and set MQTT_BIND to its IP address.
2. Reserve the first account for IDmate. Use a separate account for each
   stick, with the device name from its topic as username. For example,
   for tele/vw_id/data and tele/ev2/data use the following template.
   Replace every password with a different random value.

   ```env
   MQTT_BIND=192.0.2.10
   MQTT_USERS=app:<app-password>,vw_id:<first-password>,ev2:<second-password>
   ```

3. Enter only the corresponding device credentials in each stick. Restart the
   stack with the updated environment. Keep the port on a trusted network
   or VPN. Check for new readings and the broker health indicator.

On a non-loopback bind the broker refuses to start without both kinds of
accounts. IDmate reads the telemetry and writes device configurations.
Each stick may write only tele/<device>/data and read tele/<device>/cfg.
The healthcheck account is reserved. Names can contain letters, digits,
underscores, dots and hyphens. Passwords cannot contain commas. Use single
quotes in .env to protect special characters. On loopback, configured users
retain the previous access to all topics. To disable authentication return
to MQTT_BIND=127.0.0.1 first. Do not expose a loopback listener via another
port mapping or proxy.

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
