# Mosquitto MQTT broker

The broker the sticks send to. `entrypoint.sh` writes the configuration on every start from `.env`; changes in `mosquitto.conf` are lost.

## Who may connect

**As delivered: everyone who reaches the port.** That is fine in the home network. The telemetry is AES-encrypted, but without a sign-in anyone can send to your server and see when which vehicle sends. **Before you open the port to the internet, switch the sign-in on:**

1. Enter a user and password in every stick (its web page, section MQTT) and in everything else that uses this broker. An open broker accepts them too, so nothing stops working yet.
2. Add the same pairs to `.env`:

   ```env
   MQTT_USERS=car1:a-long-password,car2:another-long-password
   ```

3. Restart: `docker compose up -d`. The log says `users from MQTT_USERS`, and clients without a valid password are turned away.

- Passwords must not contain a comma. Put the value in single quotes if it contains `$` or `#`.
- IDmate itself signs in as the first user of the list. `MQTT_USER` and `MQTT_PASS` in the environment of the `triplog` service name another one.
- Every user may read and send on all topics.
- The hashed passwords are only kept inside the container; `healthcheck` is a user the container creates for its own check.

Back to an open broker: empty `MQTT_USERS` and restart.

## TLS

The broker itself speaks plain MQTT on port 1883 (`MQTT_PORT` outside, default 3005). The LTE stick cannot do MQTT over TLS; the content is protected by the AES key, the sign-in is not. Use a password that is used nowhere else.

For clients that can do TLS, put a TCP proxy with your certificate in front (Traefik, HAProxy, Nginx `stream`) or use a VPN to the home network.

## Testing

```bash
# Subscribe and send from any computer with the Mosquitto clients
mosquitto_sub -h 192.168.x.y -p 3005 -u car1 -P 'a-long-password' -t 'tele/#' -v
mosquitto_pub -h 192.168.x.y -p 3005 -u car1 -P 'a-long-password' -t 'test/hello' -m 'hi'

# From inside the container
docker compose exec mosquitto mosquitto_sub -h localhost -u car1 -P 'a-long-password' -t '#' -v
```

Leave out `-u` and `-P` while `MQTT_USERS` is empty.

## Files

```
mosquitto/
  entrypoint.sh     -- Writes the configuration and the users, then starts the broker
  mosquitto.conf    -- Written by entrypoint.sh
  README.md         -- This file
```
