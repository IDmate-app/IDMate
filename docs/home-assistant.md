# Home Assistant

[← README](../README.md)

Home Assistant sends the wallbox meter readings to IDmate every 15 minutes. IDmate turns them into charge sessions with energy and cost.

![Charge flow](diagrams/charge-flow.svg)

Ready-made files: [homeassistant/](../homeassistant/) — `idmate_charge_tracker.yaml` (wallbox readings) and `idmate_vehicle_telemetry.yaml` (older way for vehicle data; the integration below is easier).

## Vehicle values (cars without the stick)

The integration [IDMate-HA](https://github.com/IDmate-app/IDMate-HA) sends the values of a car that is already in Home Assistant to IDmate, or the other way round.

1. In IDmate: **Settings → Interfaces → Home Assistant**: generate a token and set the vehicle to **Home Assistant → IDmate**.
2. In Home Assistant: add **IDMate Telemetry** → **Export: Home Assistant → IDmate**, enter address and token, choose the vehicle, assign the sensors.

Use one source per vehicle only: turn off `idmate_vehicle_telemetry.yaml` for this car.

**Tesla with TeslaMate:** no Home Assistant needed. Under **Settings → Interfaces → TeslaMate** choose the vehicle and enter the MQTT broker TeslaMate sends to. The broker's port must be reachable from the IDmate container (TeslaMate's own compose file publishes it only on the server itself: `127.0.0.1:1883:1883`). While TeslaMate delivers values, those of other sources for this vehicle are not stored.

## Wallbox readings

**1. REST command** in `configuration.yaml`:

```yaml
rest_command:
  idmate_charge_reading:
    url: "http://192.168.x.y:3004/api/charge/reading"
    method: POST
    headers:
      Content-Type: application/json
      Authorization: "Bearer {{ states('input_text.idmate_token') }}"
    payload: >-
      {
        "timestamp": "{{ utcnow().strftime('%Y-%m-%dT%H:%M:%SZ') }}",
        "vehicle": "{{ states('input_select.wallbox_vehicle') }}",
        "kwh": {{ states('sensor.wallbox_energy_15m') | float(0) }},
        "meter_start": {{ states('sensor.wallbox_meter_start') | float(0) }},
        "meter_end": {{ states('sensor.wallbox_meter_end') | float(0) }},
        "tibber_price": {{ states('sensor.tibber_price') | float(none) | to_json }},
        "tibber_grundgebuehr": {{ states('sensor.tibber_grundgebuehr_15m') | float(0) }},
        "odometer": {{ states('sensor.vehicle_odometer') | float(0) }}
      }
```

**2. Automation:**

```yaml
automation:
  - alias: "IDmate send charge data"
    trigger:
      - platform: time_pattern
        minutes: "/15"
    condition:
      - condition: numeric_state
        entity_id: sensor.wallbox_energy_15m
        above: 0
    action:
      - service: rest_command.idmate_charge_reading
```

Adapt the entity IDs to your installation.

## Notes

- `vehicle` is the plate as set in IDmate. `OFF` / `unknown` is fine: IDmate assigns the reading to the car that was plugged in.
- `meter_start` / `meter_end` come from a calibrated (MID) meter, e.g. via Modbus. They let IDmate find missing and double-counted energy.
- Set `CHARGE_WEBHOOK_TOKEN` in `.env` as soon as the webhook is reachable from outside.
- Resent readings (lost response) are recognised and not counted twice.

## Vehicles as HA sensors

Admin → Interfaces serves the latest values of selected vehicles over a token-protected API. The "IDMate Telemetry" Home Assistant integration reads them with the base URL and the token.
