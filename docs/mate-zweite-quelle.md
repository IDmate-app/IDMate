# Mate als weiterer Sender

Mate auf dem Tablet sendet dieselben Werte wie der Telemetrie-Stick, aber über einen eigenen, verschlüsselten Weg.
Fällt der Stick aus, kommen die Daten trotzdem an. Der Stick sendet unverändert weiter.

```mermaid
flowchart LR
  A[Auto] -->|OBD| S[Stick]
  S -->|LTE, MQTT wie bisher| B[Mosquitto]
  S -->|Bluetooth| M[Mate]
  A -->|Android Auto| M
  M -->|MQTT mit TLS, eigenes Konto| B
  B --> I[IDmate]
  I -->|Stick hat Vorrang, Mate füllt Lücken| D[(Datenbank)]
```

## Was du brauchst

- IDmate und Mate in einer Version mit dieser Funktion.
- Einen Namen, unter dem das Tablet den Server erreicht, zum Beispiel `mqtt.example.net`.
- Einen freien Port von außen oder ein VPN auf dem Tablet.

## Teil 1: Server

### 1. Konto für Mate anlegen

In der `.env` bei `MQTT_USERS` ein eigenes Konto ergänzen. Nicht das Konto des Sticks verwenden.

```env
MQTT_USERS=app:<Passwort 1>,<Gerät>:<Passwort 2>,mate:<Passwort 3>
```

- Das erste Konto gehört IDmate selbst.
- `<Gerät>` ist der Stick, sein Konto bleibt, wie es ist.
- Passwort erzeugen: `openssl rand -hex 24`

> **Achtung, wenn `MQTT_USERS` bisher leer war:** Danach muss sich jeder Client anmelden, auch der Stick.
> 1. Der Stick braucht zuerst Firmware 1.7.13 oder neuer. Ältere können sich nicht richtig anmelden.
> 2. Im Stick Benutzer (= Gerätename aus dem Topic, bei `tele/auto` also `auto`) und Passwort eintragen, dasselbe Paar hier.
> 3. Erst wenn der Stick wieder sendet, mit Mate weitermachen.
>
> Der Stick bleibt auf dem Anschluss ohne TLS (`MQTT_PORT`). Sein Modem kann kein MQTT mit TLS.

### 2. TLS einschalten

```env
MQTT_TLS_HOST=mqtt.example.net
MQTT_TLS_PORT=3006
MQTT_TLS_BIND=0.0.0.0
```

| Einstellung | Bedeutung |
|---|---|
| `MQTT_TLS_HOST` | Name des Servers, genau wie im Zertifikat. Leer = TLS aus |
| `MQTT_TLS_PORT` | Port von außen |
| `MQTT_TLS_BIND` | `127.0.0.1` = zu, VPN-Adresse = nur über das VPN, `0.0.0.0` = überall |

Der bisherige Anschluss ohne TLS (`MQTT_PORT`) bleibt, wie er ist. Gib ihn nicht ins Internet frei.

### 3. Zertifikat erzeugen

```bash
docker compose run --rm mqtt-cert
```

- Das Zertifikat gilt 825 Tage. Zum Erneuern denselben Befehl noch einmal ausführen. Mate braucht dafür nichts Neues.
- Hast du schon ein öffentliches Zertifikat, zum Beispiel von Let's Encrypt? Dann lass diesen Schritt weg und leg
  `server.crt` (mit der ganzen Kette) und `server.key` in das Volume `mosquitto-certs`.

### 4. Neu starten

```bash
docker compose up -d --force-recreate mosquitto triplog
```

Prüfen:

```bash
docker compose logs mosquitto | tail
```

Dort steht `mosquitto.conf generated (users from MQTT_USERS, TLS on 8883)`.

Zum Schluss den Port aus `MQTT_TLS_PORT` im Router an den Server weiterleiten, wenn du kein VPN benutzt.

### 5. Konto dem Auto zuweisen

1. In IDmate: **Verwaltung → Schnittstellen → Weitere Sender je Fahrzeug**.
2. Bei `mate` das Auto auswählen.
3. **QR-Code für Mate zeigen**.

Der Code enthält Passwort und AES-Schlüssel. Zeig ihn niemandem und mach kein Foto davon.

Ein Auto kann mehrere Sender haben. Der Stick zählt zuerst, danach der Sender, den du zuerst zugewiesen hast.

## Teil 2: Mate

1. Der Stick ist mit Mate gekoppelt (**Einstellungen → Dashboard → Dashboard verbinden → Telemetrie-Stick**).
2. **Einstellungen → Telemetrie → QR-Code scannen**.
3. Mate prüft sofort: „✓ Server erreicht, Zertifikat und Konto stimmen.“

Auf derselben Seite siehst du die Quellen, die Pflichtwerte und die optionalen Werte.

## Teil 3: Prüfen, dass es läuft

Fahr ein kurzes Stück.

| Wo | Was du siehst |
|---|---|
| Mate, Telemetrie | „Zuletzt bestätigt“ zeigt eine Uhrzeit, die Warteschlange geht auf 0 |
| IDmate, Weitere Sender je Fahrzeug | „Zuletzt empfangen“ zeigt eine Uhrzeit |
| ebenda, Stick läuft | „Stick sendet, dieser Sender steht bereit“, es kommen kaum Lückenwerte dazu |
| ebenda, Stick aus | „Stick still, Live-Werte kommen von hier“ |

Gegenprobe: Schalte am Stick den Upload aus und fahr ein Stück. Die Fahrt erscheint trotzdem in IDmate.

## Wenn etwas nicht geht

| Meldung in Mate | Ursache und Abhilfe |
|---|---|
| Server nicht erreicht | Port im Router, `MQTT_TLS_BIND`, VPN und Name prüfen. Die Werte bleiben gespeichert |
| Konto oder Passwort abgelehnt | `MQTT_USERS` geändert? Mosquitto neu starten, QR-Code neu scannen |
| Zertifikat nicht anerkannt | `MQTT_TLS_HOST` passt nicht zum Zertifikat: Schritt 3 und 4 wiederholen, QR-Code neu scannen |
| Verbunden, aber IDmate bestätigt nicht | Konto keinem Auto zugewiesen, AES-Schlüssel verschieden oder die Uhr des Tablets ist falsch |

Mosquitto startet nicht? Im Protokoll steht der Grund hinter `MQTT_TLS_HOST:` (Konto oder Zertifikat fehlt).

## Wie IDmate doppelte Werte vermeidet

- Werte von Mate liegen zuerst in einer eigenen Tabelle. Dann bestätigt IDmate sie, und Mate löscht sie bei sich.
- Nach 2,5 Minuten vergleicht IDmate: Hat der Stick den Moment abgedeckt, fällt der Wert von Mate weg. Sonst füllt er die Lücke.
- Sendet der Stick eine Strecke später nach, nimmt IDmate die Werte von Mate dort wieder heraus.
- Abgerechnete Monate werden nicht verändert.

## Woher Mate die Werte hat

| Quelle | Werte |
|---|---|
| Telemetrie-Stick über Bluetooth | Alle Pflichtwerte. Spannung, Strom, Energiezähler und Innentemperatur nur mit der eigenen Abfrage |
| ELM327-Modul (eigene Abfrage) | Alle Pflichtwerte und die optionalen, aber nur, solange Android Auto verbunden ist |
| Android Auto allein | Tempo, Kilometerstand, Position. Fahrten entstehen, Akkustand und kWh fehlen |

Eigene Abfrage einrichten: In Mate **Einstellungen → Telemetrie → Eigene Abfrage → Modul suchen**, das Modul antippen, **Modul prüfen**.
Ohne Android Auto fragt Mate das Auto nie. Eine Ladung nach dem Aussteigen sieht darum nur der Stick.

## Sicherheit

- TLS 1.2 oder neuer, der Name des Servers wird geprüft. Ein eigenes Zertifikat erkennt Mate am Fingerabdruck aus dem QR-Code.
- Das Konto darf nur die eigenen Werte senden und die eigenen Bestätigungen lesen.
- Die Werte sind zusätzlich mit AES-256 verschlüsselt, wie beim Stick.
- Passwort, Schlüssel und wartende Werte liegen auf dem Tablet verschlüsselt. Im Log stehen keine Positionen und keine Zugangsdaten.
- Tablet verloren? In `MQTT_USERS` das Passwort von `mate` ändern und Mosquitto neu starten. Ändere auch `MQTT_AES_KEY` (Server und Stick).
