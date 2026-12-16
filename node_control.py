from __future__ import annotations

import json
import re
import shlex
import tkinter as tk
from dataclasses import dataclass, field
from ipaddress import ip_address
from pathlib import Path
from queue import Empty, Queue
from threading import Thread, Timer
from time import monotonic
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from uuid import uuid4

import paramiko
from dotenv import dotenv_values

from mqtt_response import COMMAND_MODES, DEFAULT_PROJECT, MODE_NAMES, Broker, CommandResponse, ModeMonitor


BASE_DIR = Path(__file__).resolve().parent
COMMAND_FILE = "/home/configs/node/sshcommand"
TIMEOUT = 10


@dataclass(frozen=True)
class Node:
    name: str
    ip: str
    password: str = field(repr=False)
    broker: Broker | None = None


def parse_ip(value, label):
    if isinstance(value, str):
        try:
            return str(ip_address(value.strip()))
        except ValueError:
            pass
    raise ValueError(f"{label} in .env muss eine IPv4- oder IPv6-Adresse sein.")


def parse_password(value, label):
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} in .env muss ein nicht leerer Text sein.")
    return value


def parse_broker(value, label):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{label} muss ein JSON-Objekt sein.")
    host = value.get("host")
    username = value.get("username")
    tls = value.get("tls", False)
    if not isinstance(host, str) or not host.strip():
        raise ValueError(f"{label}.host braucht einen Hostnamen oder eine IP-Adresse.")
    if not isinstance(username, str) or not username.strip():
        raise ValueError(f"{label}.username braucht einen Benutzernamen.")
    if not isinstance(tls, bool):
        raise ValueError(f"{label}.tls muss true oder false sein.")
    port = value.get("port", 8883 if tls else 1883)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError(f"{label}.port muss eine ganze Zahl zwischen 1 und 65535 sein.")
    project = value.get("project", DEFAULT_PROJECT)
    if not isinstance(project, str) or not re.fullmatch(r"[^/+#\x00]+", project.strip()):
        raise ValueError(f"{label}.project braucht einen einzelnen MQTT-Topic-Abschnitt.")
    return Broker(
        host=host.strip(),
        port=port,
        username=username,
        password=parse_password(value.get("password"), f"{label}.password"),
        tls=tls,
        project=project.strip(),
    )


def load_nodes(path):
    with path.open(encoding="utf-8-sig") as file:
        config = dotenv_values(stream=file, interpolate=False)

    if "NODES" not in config:
        return [
            Node(
                name="Controller",
                ip=parse_ip(config.get("NODE_IP"), "NODE_IP"),
                password=parse_password(config.get("ROOT_PASSWORD"), "ROOT_PASSWORD"),
            )
        ]

    try:
        entries = json.loads(config["NODES"] or "")
    except json.JSONDecodeError as error:
        raise ValueError(
            f"NODES in .env enthält ungültiges JSON (Zeile {error.lineno}, "
            f"Spalte {error.colno} innerhalb der Liste)."
        ) from None
    if not isinstance(entries, list) or not entries:
        raise ValueError("NODES in .env muss eine JSON-Liste mit mindestens einem Node sein.")

    nodes = []
    for index, entry in enumerate(entries, 1):
        label = f"NODES, Eintrag {index}"
        if not isinstance(entry, dict):
            raise ValueError(f"{label} muss ein JSON-Objekt sein.")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{label} braucht einen Namen im Feld name.")
        nodes.append(
            Node(
                name=name.strip(),
                ip=parse_ip(entry.get("ip"), f"{label}, ip"),
                password=parse_password(entry.get("root_password"), f"{label}, root_password"),
                broker=parse_broker(entry.get("mqtt"), f"{label}, mqtt"),
            )
        )
    return nodes


def load_commands(path):
    commands = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r"\s*'([A-Za-z0-9_]+!)'\s+-\s+(\S.*)", line)
        if not match:
            raise ValueError(f"Ungültiger Eintrag in validCommands, Zeile {line_number}.")
        command, description = match.groups()
        commands.append((command, description.rstrip()))

    if not commands:
        raise ValueError("validCommands enthält keine Befehle.")
    return commands


def send_command(host, password, command, before_write=None):
    # Separate temporary files prevent overlapping sends from sharing a file.
    temp_path = shlex.quote(f"/home/configs/node/.sshcommand-{uuid4().hex}.tmp")
    destination = shlex.quote(COMMAND_FILE)
    cleanup = shlex.quote(f"rm -f {temp_path}")
    script = (
        f"trap {cleanup} 0; "
        f"printf '%s\\n' {shlex.quote(command)} > {temp_path} && "
        f"mv -f {temp_path} {destination}"
    )

    with paramiko.SSHClient() as client:
        # A fresh client reads and saves no known_hosts file.
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect(
            host,
            username="root",
            password=password,
            allow_agent=False,
            look_for_keys=False,
            timeout=TIMEOUT,
            banner_timeout=TIMEOUT,
            auth_timeout=TIMEOUT,
        )
        # Also bound the wait for the SSH server to acknowledge exec and return its status.
        timer = Timer(TIMEOUT, client.get_transport().close)
        timer.daemon = True
        timer.start()
        try:
            if before_write is not None:
                before_write()
            stdin, stdout, stderr = client.exec_command(script, timeout=TIMEOUT)
            stdin.close()
            error = stderr.read(4096).decode("utf-8", errors="replace").strip()
            exit_code = stdout.channel.recv_exit_status()
            if exit_code == -1:
                raise TimeoutError("Keine Abschlussmeldung vom Controller.")
            if exit_code:
                raise RuntimeError(error or f"Der Controller meldet Exit-Code {exit_code}.")
        finally:
            timer.cancel()


@dataclass(frozen=True)
class CommandResult:
    message: str
    failed: bool = False


def dispatch_command(node, command, target_label, progress, mode_reported=None):
    expected_mode = COMMAND_MODES.get(command)
    response = None
    mqtt_error = None
    try:
        if node.broker is not None and expected_mode is not None:
            progress(f"MQTT-Abonnement für {target_label} wird geöffnet …")
            response = CommandResponse(node.broker, expected_mode, mode_reported)
            try:
                response.connect()
            except (OSError, ValueError, RuntimeError) as error:
                mqtt_error = str(error) or "MQTT-Broker nicht erreichbar."
                response.close()
                response = None

        progress(f"{command} wird an {target_label} gesendet …")
        send_command(node.ip, node.password, command, response.arm if response else None)
        written = f"{command} wurde auf {target_label} in der Befehlsdatei abgelegt."
        if response is not None:
            progress(f"{written} Warte auf MQTT …")
            confirmed, feedback = response.wait()
            return CommandResult(f"{written} {feedback}", failed=not confirmed)
        if mqtt_error is not None:
            return CommandResult(f"{written} MQTT-Rückmeldung fehlt. {mqtt_error}", failed=True)
        if node.broker is not None:
            return CommandResult(f"{written} Für diesen Befehl ist kein MQTT-Sollzustand hinterlegt.")
        return CommandResult(written)
    finally:
        if response is not None:
            response.close()


def show_controls(root, nodes, commands):
    root.title("Axos Node Control")
    root.resizable(False, False)
    panel = ttk.Frame(root, padding=18)
    panel.grid(sticky="nsew")
    monitor_events = Queue()
    monitor = None
    monitor_generation = 0
    monitor_status = True
    observed_mode = None
    buttons = []
    active_command = None
    command_started = 0
    command_confirmed = False
    failed_command = None
    flash_timer = None

    ttk.Label(panel, text="Node").grid(sticky="w")
    targets = ttk.Combobox(
        panel,
        state="readonly",
        width=67,
        values=[f"{node.name} ({node.ip})" for node in nodes],
    )
    targets.grid(sticky="ew")
    targets.current(0)

    def paint_buttons():
        target_index = targets.current()
        enabled = target_index >= 0 and active_command is None
        for command, button in buttons:
            color = "#f4f4f5"
            if observed_mode is not None and COMMAND_MODES.get(command) == observed_mode:
                color = "#86d9a1"
            if command == active_command and not command_confirmed:
                colors = ("#ffcf66", "#fff1c9")
                phase = int((monotonic() - command_started) / 0.4) % len(colors)
                color = colors[phase]
            if (target_index, command) == failed_command:
                color = "#fa9298"
            button.configure(
                background=color,
                activebackground=color,
                state="normal" if enabled else "disabled",
            )

    def set_status(message):
        status.configure(state="normal")
        status.delete("1.0", "end")
        status.insert("1.0", message)
        status.configure(state="disabled")
        status.yview_moveto(0)

    def stop_monitor():
        nonlocal monitor
        if monitor is not None:
            Thread(target=monitor.close, daemon=True).start()
            monitor = None

    def select_target(_event=None):
        nonlocal monitor, monitor_generation, monitor_status, observed_mode
        stop_monitor()
        monitor_generation += 1
        generation = monitor_generation
        observed_mode = None
        monitor_status = True
        paint_buttons()
        broker = nodes[targets.current()].broker
        if broker is None:
            set_status("Zum Senden auf einen Befehlsbutton klicken.")
            return
        set_status("Verbindung zum MQTT-Broker wird aufgebaut …")
        monitor = ModeMonitor(broker, lambda update: monitor_events.put((generation, update)))
        try:
            monitor.start()
        except (OSError, ValueError, RuntimeError) as error:
            stop_monitor()
            set_status(f"MQTT-Verbindung fehlgeschlagen. {error}")

    def poll_monitor():
        nonlocal observed_mode, monitor_timer
        while True:
            try:
                generation, update = monitor_events.get_nowait()
            except Empty:
                break
            if generation != monitor_generation:
                continue
            if isinstance(update, int):
                observed_mode = update
                if monitor_status:
                    set_status(f"MQTT meldet {MODE_NAMES[update]} ({update}).")
            elif isinstance(update, str):
                observed_mode = None
                if monitor_status:
                    set_status(update)
            elif monitor_status and observed_mode is None:
                set_status("MQTT verbunden. Warte auf den aktuellen Modus …")
            paint_buttons()
        monitor_timer = root.after(100, poll_monitor)

    def close_window(event):
        if event.widget is root:
            root.after_cancel(monitor_timer)
            stop_monitor()

    def clear_failure():
        nonlocal failed_command, flash_timer
        failed_command = None
        flash_timer = None
        paint_buttons()

    def send_selected(command):
        nonlocal active_command, command_started, command_confirmed
        nonlocal failed_command, flash_timer, monitor_status
        target_index = targets.current()
        if target_index < 0 or active_command is not None:
            return
        if flash_timer is not None:
            root.after_cancel(flash_timer)
            clear_failure()
        node = nodes[target_index]
        target_label = targets.get()
        events = Queue()
        command_started = monotonic()
        command_confirmed = False
        monitor_status = False
        active_command = command
        targets.configure(state="disabled")
        set_status(f"{command} wird vorbereitet …")
        paint_buttons()

        def wait_for_result():
            nonlocal active_command, command_confirmed, failed_command, flash_timer, observed_mode
            try:
                while True:
                    event = events.get_nowait()
                    if isinstance(event, CommandResult):
                        break
                    if isinstance(event, int):
                        observed_mode = event
                        command_confirmed = COMMAND_MODES.get(command) == event
                    else:
                        set_status(event)
            except Empty:
                paint_buttons()
                root.after(80, wait_for_result)
                return

            active_command = None
            if event.failed:
                failed_command = (target_index, command)
                flash_timer = root.after(900, clear_failure)
            set_status(event.message)
            targets.configure(state="readonly")
            paint_buttons()

        def worker():
            try:
                outcome = dispatch_command(node, command, target_label, events.put, events.put)
            except paramiko.AuthenticationException:
                outcome = CommandResult(f"Anmeldung bei {target_label} fehlgeschlagen.", failed=True)
            except (OSError, EOFError, paramiko.SSHException, RuntimeError) as error:
                detail = str(error) or "Keine Antwort vom Controller."
                outcome = CommandResult(f"{target_label} hat den Versand nicht bestätigt. {detail}", failed=True)
            events.put(outcome)

        Thread(target=worker, daemon=True).start()
        root.after(80, wait_for_result)

    ttk.Label(panel, text="Befehle").grid(sticky="w", pady=(14, 6))
    for command, label in commands:
        button = tk.Button(
            panel,
            text=label,
            command=lambda selected=command: send_selected(selected),
            anchor="w",
            foreground="#1f2937",
            disabledforeground="#475569",
            padx=12,
            pady=6,
        )
        button.grid(sticky="ew", pady=(0, 6))
        buttons.append((command, button))
    targets.bind("<<ComboboxSelected>>", select_target)
    status = ScrolledText(
        panel,
        width=1,
        height=4,
        wrap="word",
        font="TkDefaultFont",
        padx=6,
        pady=4,
        state="disabled",
    )
    status.grid(sticky="ew", pady=(6, 0))
    monitor_timer = root.after(100, poll_monitor)
    root.bind("<Destroy>", close_window, add="+")
    select_target()


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        nodes = load_nodes(BASE_DIR / ".env")
        commands = load_commands(BASE_DIR / "validCommands")
    except FileNotFoundError as error:
        messagebox.showerror(
            "Axos Node Control",
            f"{Path(error.filename).name} fehlt. Hinweise zur Einrichtung stehen in README.md.",
            parent=root,
        )
        root.destroy()
        return
    except (OSError, ValueError) as error:
        messagebox.showerror("Axos Node Control", str(error), parent=root)
        root.destroy()
        return

    show_controls(root, nodes, commands)
    root.deiconify()
    root.mainloop()


if __name__ == "__main__":
    main()
