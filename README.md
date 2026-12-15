# Axos Node Control

## Einrichtung unter Windows

Voraussetzung ist Python 3 mit Tkinter. Diese Befehle einmal in PowerShell im Projektordner ausführen.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

In `.env` die IP-Adresse und das Root-Passwort des Controllers eintragen. Platzhalter im Beispiel ersetzen. Passwörter mit Leerzeichen oder `#` in Anführungszeichen setzen. Die Datei enthält das Passwort im Klartext.

## Bedienung

`Start.cmd` doppelklicken, einen Befehl aus `validCommands` auswählen und **Befehl senden** anklicken. Der Controller muss SSH auf Port 22 und die Anmeldung als `root` mit Passwort erlauben.

Für jeden Befehl öffnet die App eine eigene SSH-Verbindung. Sie schreibt den Befehl mit Zeilenumbruch in eine temporäre Datei unter `/home/configs/node/` und benennt die Datei anschließend in `sshcommand` um. Jede Sendung verwendet einen eigenen temporären Dateinamen. Sobald die Serverantwort vorliegt, schließt die App die Verbindung. Die Erfolgsmeldung bestätigt das Ablegen der Datei.

Die App akzeptiert neue und geänderte SSH-Host-Keys ohne Rückfrage. Wer sich im Netz als Controller ausgibt, kann dadurch das Root-Passwort abfangen. Nur in einem vertrauenswürdigen Netz einsetzen.
