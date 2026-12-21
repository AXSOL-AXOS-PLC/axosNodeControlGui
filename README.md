# Axos Node Control

<img src=".app/assets/axosNodeControl-logo.png" width="112" height="112" alt="Axos Node Control Pixelart-Logo">

## Einrichtung unter Windows

Das Release-ZIP im Explorer über **Alle extrahieren** vollständig entpacken. `Start.cmd` anschließend im entpackten Ordner öffnen. Dort liegt auch der Unterordner `.app` mit dem Installationsskript und dem Programmcode.

Unter Windows x64 prüft `Start.cmd` Python, Tkinter und die benötigten Python-Pakete. Bei Bedarf legt es `.app/.venv` an und installiert fehlende Komponenten aus `.app/installers`. Wenn dort Dateien fehlen, nutzt es python.org oder PyPI.

Für einen Rechner ohne Internet den Projektordner einschließlich `.app/installers` kopieren. Der Ordner enthält den Windows-x64-Installer für Python 3.14 mit Tkinter und pip sowie die Offline-Pakete für Python 3.13 und 3.14. `.app/.venv` wird auf dem Zielrechner erstellt.

## Konfiguration in .env

Vor dem ersten Start die Datei `.env.example` als `.env` neben `Start.cmd` kopieren und die Platzhalter ersetzen. `NODES` enthält eine JSON-Liste mit einem Objekt pro Controller. Das jeweilige MQTT-Objekt steht im selben Node-Eintrag wie die SSH-Zugangsdaten. [Vorlage](.env.example)

```dotenv
NODES='[
  {
    "name": "Node 1",
    "ip": "192.168.1.100",
    "root_password": "hier-das-erste-passwort-eintragen",
    "mqtt": {
      "project": "ENCI2609",
      "node_number": 1,
      "host": "mqtt-node1.example.net",
      "port": 1883,
      "username": "node1-reader",
      "password": "mqtt-passwort-1",
      "tls": false
    }
  },
  {
    "name": "Node 2",
    "ip": "192.168.1.101",
    "root_password": "hier-das-zweite-passwort-eintragen",
    "mqtt": {
      "project": "TRLY2608",
      "node_number": 2,
      "host": "mqtt-node2.example.net",
      "port": 1883,
      "username": "node2-reader",
      "password": "mqtt-passwort-2",
      "tls": false
    }
  }
]'
```

| Feld | Bedeutung |
| --- | --- |
| `name` | Name des Nodes im Auswahlfeld. |
| `ip` | IPv4- oder IPv6-Adresse für SSH. |
| `root_password` | Passwort für die SSH-Anmeldung als `root`. |
| `mqtt.host` | Hostname oder IP-Adresse des MQTT-Brokers. |
| `mqtt.username`, `mqtt.password` | Zugangsdaten für das MQTT-Abonnement. |
| `mqtt.project` | Projektpräfix des Topics. Der Standardwert ist `TRLY2608`. |
| `mqtt.node_number` | Node-Nummer im MQTT-Topic als ganze Zahl ab 1. Der Standardwert ist 1. |
| `mqtt.tls` | Standardmäßig `false`. Bei `true` prüft die App das Broker-Zertifikat. |
| `mqtt.port` | JSON-Zahl. Der Standardport ist 1883 ohne TLS und 8883 mit TLS. |

Die einfachen Anführungszeichen um die Liste gehören zur `.env`-Syntax. Innerhalb der Liste gelten die JSON-Regeln. In Passwörtern bleiben `=` und ein wörtliches `^J` unverändert. Apostrophe, doppelte Anführungszeichen, Backslashes und echte Zeilenumbrüche lassen sich als `\u0027`, `\u0022`, `\u005c` und `\u000a` angeben. Die Datei enthält die Passwörter im Klartext und wird von Git ignoriert.

Für den SSH-Versand mit Dateibestätigung genügt je Node ein Eintrag mit `name`, `ip` und `root_password`. Die ältere Einzelkonfiguration mit `NODE_IP` und `ROOT_PASSWORD` wird weiterhin eingelesen, wenn `NODES` fehlt.

## MQTT-Rückmeldung

Das Antwort-Topic lautet `<project>/Node/<node_number>/cmdResponse`, zum Beispiel `ENCI2609/Node/2/cmdResponse` für `"project": "ENCI2609"` und `"node_number": 2`. Der Broker-Benutzer braucht Leserechte für dieses Topic.

Für die Bestätigung eines Befehls wartet die App vor dem SSH-Versand auf das MQTT-Abonnement. Sie berücksichtigt neue Nachrichten ab dem Start des SSH-Schreibbefehls und ignoriert gespeicherte Nachrichten. Nach dem Versand wartet sie bis zu zehn Sekunden auf den Sollwert im zugehörigen MQTT-Feld. Bei einem anderen Modus zeigt sie nach Ablauf den zuletzt empfangenen Wert an. Falls das Abonnement fehlschlägt, läuft der SSH-Versand weiter und die App meldet die fehlende Rückmeldung.

| SSH-Befehl | Erwarteter Wert | Modus |
| --- | --- | --- |
| `OpModeInverterStop!` | 1 | `inverterStop` |
| `OpModeAutomatic!` | 2 | `automaticMode` |
| `OpModeManual!` | 3 | `manualMode` |
| `OpModeTuStop!` | 4 | `tuStop` |

Der Wert 0 steht für `unknown`. Die Payload enthält keine Befehls-ID. Die App beobachtet den gemeldeten Modus. Auf einem gemeinsamen Broker unterscheidet sie die Topics anhand von Projekt und Node-Nummer.

Für Handbefehle gelten diese MQTT-Sollwerte. Die Zuordnungen stehen unter `COMMAND_MODES` in `.app/mqtt_response.py`.

| MQTT-Feld | Sollwerte |
| --- | --- |
| `inverter_opMode` | 1 `energySafe`, 2 `standby`, 3 `DCconnect`, 4 `ACconnect`, 5 `CCCV` |
| `container_1_opMode` bis `container_3_opMode` | 1 `powerOn`, 2 `powerOff` |

## Bedienung

`Start.cmd` doppelklicken und das gewünschte Projekt im Dropdown auswählen. Beim Start ist das Dropdown leer. Nach der Auswahl erscheinen die Befehlsbuttons aus `.app/validCommands` für den gewählten Node. Der Controller muss SSH auf Port 22 und die Anmeldung als `root` mit Passwort erlauben.

Sobald der ausgewählte Node per MQTT `node_opMode = 3` meldet, erscheinen in der scrollbaren Befehlsliste die Handbedienung des Inverters und die verfügbaren Container. Ein Container erscheint, wenn die MQTT-Payload seinen Schlüssel `container_1_opMode`, `container_2_opMode` oder `container_3_opMode` enthält. Beim Verlassen des Handbetriebs oder beim Node-Wechsel blendet die App die Zusatzbefehle aus.

Die Inverter-Befehle stehen in drei Spalten. Die Buttons eines Containers stehen untereinander in der Spalte seiner Nummer.

Die MQTT-LED neben der Node-Auswahl leuchtet gelb beim Verbindungsaufbau, grün bei aktivem Abonnement und rot bei einem Fehler oder Verbindungsabbruch. Grau steht für einen Node ohne MQTT-Konfiguration.

Die App abonniert den MQTT-Modus nach der ersten Projektauswahl und bei jedem Node-Wechsel. Einen beim Broker gespeicherten Modus zeigt sie sofort an. Andernfalls wartet sie auf die nächste Veröffentlichung. Grün markiert den empfangenen MQTT-Modus. Der gedrückte Button blinkt gelb, solange der Versand oder die Rückmeldung aussteht. Bei einem Fehler oder MQTT-Timeout leuchtet er kurz rot. Das scrollbare Statusfeld wächst beim Vergrößern des Fensters mit. Neue Meldungen verändern die gewählte Fenstergröße nicht.

Unter **Einstellungen** kannst du mit **Dark Stil aktivieren** oder **Light Stil aktivieren** zum jeweils anderen Stil wechseln. Der dunkle Stil ist an VS Code angelehnt. Die Windows-Titelleiste folgt der Auswahl. Die App speichert den Stil für dein Windows-Konto und lädt ihn beim nächsten Start.

Für jeden Befehl öffnet die App eine eigene SSH-Verbindung. Sie schreibt den Befehl mit Zeilenumbruch in eine temporäre Datei unter `/home/configs/node/` und benennt die Datei anschließend in `sshcommand` um. Jede Sendung verwendet einen eigenen temporären Dateinamen. Sobald die SSH-Serverantwort vorliegt, schließt die App die SSH-Verbindung und meldet das Ablegen der Datei. Bei konfiguriertem MQTT ergänzt sie den gemeldeten Modus.

Die App akzeptiert neue und geänderte SSH-Host-Keys ohne Rückfrage. Wer sich im Netz als Controller ausgibt, kann dadurch das Root-Passwort abfangen. Nur in einem vertrauenswürdigen Netz einsetzen.
