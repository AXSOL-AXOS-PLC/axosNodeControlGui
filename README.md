# Axos Node Control

## Einrichtung unter Windows

Unter Windows x64 prüft `Start.cmd` Python, Tkinter und die benötigten Python-Pakete. Bei Bedarf legt es `.app/.venv` an und installiert fehlende Komponenten aus `.app/installers`. Wenn dort Dateien fehlen, nutzt es python.org oder PyPI.

Für einen Rechner ohne Internet den Projektordner einschließlich `.app/installers` kopieren. Der Ordner enthält den Windows-x64-Installer für Python 3.14 mit Tkinter und pip sowie die Offline-Pakete für Python 3.13 und 3.14. `.app/.venv` wird auf dem Zielrechner erstellt.

Beim ersten Start `.env.example` als `.env` kopieren. Darin unter `NODES` für jeden Controller ein JSON-Objekt mit `name`, `ip` und `root_password` eintragen. Die Namen erscheinen zusammen mit den IP-Adressen im Auswahlfeld.

```dotenv
NODES='[
  {"name": "Node 1", "ip": "192.168.1.100", "root_password": "erstes-passwort"},
  {"name": "Node 2", "ip": "192.168.1.101", "root_password": "zweites-passwort"}
]'
```

Die einfachen Anführungszeichen um die Liste gehören zur `.env`-Syntax. Innerhalb der Liste gelten die JSON-Regeln. In einem Passwort lassen sich Apostrophe als `\u0027`, doppelte Anführungszeichen als `\u0022` und Backslashes als `\u005c` schreiben. Die Datei enthält die Passwörter im Klartext.

Die bisherige Konfiguration mit `NODE_IP` und `ROOT_PASSWORD` funktioniert weiterhin für einen Controller. Beim Umstieg auf `NODES` können diese beiden Zeilen durch die Liste ersetzt werden.

## MQTT-Rückmeldung

Für MQTT bekommt jeder Node in `NODES` ein zusätzliches Objekt `mqtt`. Das Beispiel in [.env.example](.env.example) enthält zwei vollständige Nodes.

```json
"mqtt": {
  "project": "ENCI2609",
  "host": "mqtt-node1.example.net",
  "port": 1883,
  "username": "node1-reader",
  "password": "mqtt-passwort-1",
  "tls": false
}
```

Das Feld `project` legt den ersten Teil des Topics fest. Für `ENCI2609` abonniert die App `ENCI2609/Node/1/cmdResponse`. Der Broker-Benutzer braucht dafür Leserechte. Fehlt das Feld, gilt wie bisher `TRLY2608`.

Standardmäßig verwendet die App Port 1883 mit `"tls": false`. Bei `"tls": true` prüft die App das Broker-Zertifikat und verwendet standardmäßig Port 8883. Ohne das Objekt `mqtt` verwendet die App den SSH-Versand mit Dateibestätigung.

Für die Bestätigung eines Befehls wartet die App vor dem SSH-Versand auf das MQTT-Abonnement. Sie berücksichtigt neue Nachrichten ab dem Start des SSH-Schreibbefehls und ignoriert gespeicherte Nachrichten. Nach dem Versand wartet sie bis zu zehn Sekunden auf den erwarteten `node_opMode`. Bei einem anderen Modus zeigt sie nach Ablauf den zuletzt empfangenen Wert an. Falls das Abonnement fehlschlägt, läuft der SSH-Versand weiter und die App meldet die fehlende Rückmeldung.

| SSH-Befehl | Erwarteter Wert | Modus |
| --- | --- | --- |
| `OpModeInverterStop!` | 1 | `inverterStop` |
| `OpModeAutomatic!` | 2 | `automaticMode` |
| `OpModeManual!` | 3 | `manualMode` |
| `OpModeTuStop!` | 4 | `tuStop` |

Der Wert 0 steht für `unknown`. Die Payload enthält keine Befehls-ID. Die App beobachtet den gemeldeten Modus. Mehrere Projekte können sich einen Broker teilen, wenn sie unter ihren jeweiligen Projektpfaden veröffentlichen.

## Bedienung

`Start.cmd` doppelklicken, den gewünschten Node auswählen und auf den passenden Befehlsbutton klicken. Die Buttons stammen aus `.app/validCommands`. Beim Start ist der erste konfigurierte Node vorausgewählt. Der Controller muss SSH auf Port 22 und die Anmeldung als `root` mit Passwort erlauben.

Die App abonniert den MQTT-Modus des ausgewählten Nodes beim Start und bei jedem Node-Wechsel. Einen beim Broker gespeicherten Modus zeigt sie sofort an. Andernfalls wartet sie auf die nächste Veröffentlichung. Grün markiert den empfangenen MQTT-Modus. Der gedrückte Button blinkt gelb, solange der Versand oder die Rückmeldung aussteht. Bei einem Fehler oder MQTT-Timeout leuchtet er kurz rot. Das scrollbare Statusfeld wächst beim Vergrößern des Fensters mit. Neue Meldungen verändern die gewählte Fenstergröße nicht.

Unter **Einstellungen** kannst du mit **Dark Stil aktivieren** oder **Light Stil aktivieren** zum jeweils anderen Stil wechseln. Der dunkle Stil ist an VS Code angelehnt. Die Windows-Titelleiste folgt der Auswahl. Die App speichert den Stil für dein Windows-Konto und lädt ihn beim nächsten Start.

Für jeden Befehl öffnet die App eine eigene SSH-Verbindung. Sie schreibt den Befehl mit Zeilenumbruch in eine temporäre Datei unter `/home/configs/node/` und benennt die Datei anschließend in `sshcommand` um. Jede Sendung verwendet einen eigenen temporären Dateinamen. Sobald die SSH-Serverantwort vorliegt, schließt die App die SSH-Verbindung und meldet das Ablegen der Datei. Bei konfiguriertem MQTT ergänzt sie den gemeldeten Modus.

Die App akzeptiert neue und geänderte SSH-Host-Keys ohne Rückfrage. Wer sich im Netz als Controller ausgibt, kann dadurch das Root-Passwort abfangen. Nur in einem vertrauenswürdigen Netz einsetzen.
