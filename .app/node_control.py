from __future__ import annotations

import json
import re
import shlex
import sys
import tkinter as tk
from dataclasses import dataclass, field
from ipaddress import ip_address
from os import environ
from pathlib import Path
from queue import Empty, Queue
from tempfile import NamedTemporaryFile
from threading import Thread, Timer
from time import monotonic
from tkinter import messagebox, ttk
from uuid import uuid4

import paramiko
from dotenv import dotenv_values

from mqtt_response import COMMAND_MODES, DEFAULT_PROJECT, MODE_NAMES, Broker, CommandResponse, ModeMonitor, NodeState


BASE_DIR = Path(__file__).resolve().parent
WINDOW_ICON = BASE_DIR / "assets" / "axosNodeControl.ico"
WINDOWS_APP_ID = "AXSOL.AxosNodeControl"
SETTINGS_FILE = Path(environ.get("LOCALAPPDATA") or Path.home() / ".config") / "AxosNodeControl" / "settings.json"
COMMAND_FILE = "/home/configs/node/sshcommand"
TIMEOUT = 10
MQTT_INDICATORS = {
    "off": ("#8b949e", "MQTT aus"),
    "connecting": ("#d99a1a", "MQTT verbindet …"),
    "connected": ("#2eae60", "MQTT verbunden"),
    "error": ("#e34f4f", "MQTT Fehler"),
}
PALETTES = {
    "light": {
        "window": "#f0f0f0",
        "surface": "#ffffff",
        "text": "#1f2937",
        "muted": "#475569",
        "button": "#f4f4f5",
        "border": "#a7adb7",
        "selection": "#c8def7",
        "success": "#86d9a1",
        "pending": ("#ffcf66", "#fff1c9"),
        "error": "#fa9298",
    },
    "dark": {
        "window": "#181818",
        "surface": "#1f1f1f",
        "text": "#d4d4d4",
        "muted": "#ababab",
        "button": "#2b2b2b",
        "border": "#474747",
        "selection": "#264f78",
        "focus": "#3794ff",
        "success": "#23643d",
        "pending": ("#875611", "#613d12"),
        "error": "#913647",
    },
}


@dataclass(frozen=True)
class Node:
    name: str
    ip: str
    password: str = field(repr=False)
    broker: Broker | None = None


def load_theme(path):
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "light"
    return "dark" if isinstance(settings, dict) and settings.get("theme") == "dark" else "light"


def save_theme(path, theme):
    path.parent.mkdir(parents=True, exist_ok=True)
    file = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temporary_path = Path(file.name)
    try:
        with file:
            json.dump({"theme": theme}, file)
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def update_windows_caption(root, theme):
    if root.tk.call("tk", "windowingsystem") != "win32" or not root.winfo_ismapped():
        return

    from ctypes import WinDLL, byref, sizeof, wintypes

    user32 = WinDLL("user32")
    dwmapi = WinDLL("dwmapi")
    get_ancestor = user32.GetAncestor
    get_ancestor.argtypes = (wintypes.HWND, wintypes.UINT)
    get_ancestor.restype = wintypes.HWND
    # Tk exposes a child HWND. DWM attributes belong on its top-level window.
    hwnd = get_ancestor(root.winfo_id(), 2)  # GA_ROOT
    if not hwnd:
        return

    set_attribute = dwmapi.DwmSetWindowAttribute
    set_attribute.argtypes = (wintypes.HWND, wintypes.DWORD, wintypes.LPCVOID, wintypes.DWORD)
    dark = theme == "dark"
    # Explicit colors also support the app's dark setting on a light Windows desktop.
    palette = PALETTES[theme]
    caption = text = 0xFFFFFFFF  # DWMWA_COLOR_DEFAULT
    if dark:
        caption = int.from_bytes(bytes.fromhex(palette["window"][1:]), "little")
        text = int.from_bytes(bytes.fromhex(palette["text"][1:]), "little")
    attributes = (
        (20, wintypes.BOOL(dark)),  # DWMWA_USE_IMMERSIVE_DARK_MODE
        (35, wintypes.DWORD(caption)),  # DWMWA_CAPTION_COLOR
        (36, wintypes.DWORD(text)),  # DWMWA_TEXT_COLOR
    )
    for attribute, value in attributes:
        set_attribute(hwnd, attribute, byref(value), sizeof(value))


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
    node_number = value.get("node_number", 1)
    if type(node_number) is not int or node_number < 1:
        raise ValueError(f"{label}.node_number muss eine ganze Zahl ab 1 sein.")
    return Broker(
        host=host.strip(),
        port=port,
        username=username,
        password=parse_password(value.get("password"), f"{label}.password"),
        tls=tls,
        project=project.strip(),
        node_number=node_number,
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


def manual_command_group(command):
    if command.startswith("ManualInverter"):
        return "Inverter"
    container = re.match(r"ManualContainer([0-9]+)", command)
    if container:
        return f"Container {container[1]}"
    return None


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


def add_autohiding_scrollbar(view):
    scrollbar = ttk.Scrollbar(view.master, orient="vertical", command=view.yview)
    scrollbar.grid(row=0, column=1, sticky="ns")
    # Keep wrapping and alignment stable when a scrollbar appears or disappears.
    view.master.columnconfigure(1, minsize=scrollbar.winfo_reqwidth())
    scrollbar.grid_remove()

    def update_scrollbar(first, last):
        scrollbar.set(first, last)
        has_overflow = float(first) > 0 or float(last) < 1
        is_visible = bool(scrollbar.winfo_manager())
        if has_overflow and not is_visible:
            scrollbar.grid()
        elif not has_overflow and is_visible:
            scrollbar.grid_remove()

    view.configure(yscrollcommand=update_scrollbar)


def show_controls(root, nodes, commands):
    root.title("Axos Node Control")
    if root.tk.call("tk", "windowingsystem") == "win32" and WINDOW_ICON.is_file():
        root.iconbitmap(str(WINDOW_ICON))
    root.resizable(True, True)
    root.rowconfigure(1, weight=1)
    root.columnconfigure(0, weight=1)
    style = ttk.Style(root)
    style.theme_use("clam")
    theme = load_theme(SETTINGS_FILE)
    toolbar = ttk.Frame(root, padding=(12, 4))
    toolbar.grid(row=0, column=0, sticky="ew")
    settings_button = ttk.Menubutton(toolbar, text="Einstellungen", style="Settings.TMenubutton", takefocus=True)
    settings_button.grid(sticky="w")
    settings_menu = tk.Menu(settings_button, tearoff=False)
    settings_button.configure(menu=settings_menu)
    panel = ttk.Frame(root, padding=18)
    panel.grid(row=1, column=0, sticky="nsew")
    panel.columnconfigure(0, weight=1)
    monitor_events = Queue()
    monitor = None
    monitor_generation = 0
    monitor_status = True
    observed_state = None
    available_manual_groups = set()
    buttons = []
    manual_panels = {}
    active_command = None
    command_started = 0
    command_confirmed = False
    failed_command = None
    flash_timer = None

    node_header = ttk.Frame(panel)
    node_header.grid(sticky="ew", pady=(0, 3))
    node_header.columnconfigure(0, weight=1)
    ttk.Label(node_header, text="Projekt / Node").grid(row=0, column=0, sticky="w")
    mqtt_led = tk.Canvas(node_header, width=12, height=12, borderwidth=0, highlightthickness=0)
    mqtt_led.grid(row=0, column=1, padx=(0, 4))
    mqtt_dot = mqtt_led.create_oval(2, 2, 10, 10, outline="")
    mqtt_label = ttk.Label(node_header, width=19)
    mqtt_label.grid(row=0, column=2, sticky="e")
    targets = ttk.Combobox(
        panel,
        state="readonly",
        width=67,
        values=[f"{node.name} ({node.ip})" for node in nodes],
    )
    targets.grid(sticky="ew")

    def show_mqtt_status(state):
        color, label = MQTT_INDICATORS[state]
        mqtt_led.itemconfigure(mqtt_dot, fill=color)
        mqtt_label.configure(text=label)

    def paint_buttons():
        palette = PALETTES[theme]
        target_index = targets.current()
        enabled = target_index >= 0 and active_command is None
        for group, group_panel in manual_panels.items():
            if group in available_manual_groups:
                group_panel.grid()
            else:
                group_panel.grid_remove()
        for command, group, button in buttons:
            color = palette["button"]
            target = COMMAND_MODES.get(command)
            if target is not None and target.matches(observed_state):
                color = palette["success"]
            if command == active_command and not command_confirmed:
                colors = palette["pending"]
                phase = int((monotonic() - command_started) / 0.4) % len(colors)
                color = colors[phase]
            if (target_index, command) == failed_command:
                color = palette["error"]
            button.configure(
                background=color,
                activebackground=color,
                foreground=palette["text"],
                activeforeground=palette["text"],
                disabledforeground=palette["muted"],
                highlightbackground=palette["window"],
                highlightcolor=palette.get("focus", palette["border"]),
                state="normal" if enabled and (group is None or group in available_manual_groups) else "disabled",
            )

    def apply_theme():
        palette = PALETTES[theme]
        window, surface = palette["window"], palette["surface"]
        text, border, selection = palette["text"], palette["border"], palette["selection"]
        root.configure(background=window)
        command_canvas.configure(background=window)
        mqtt_led.configure(background=window)
        settings_menu.configure(
            background=window, foreground=text,
            activebackground=selection, activeforeground=text,
        )
        settings_menu.entryconfigure(
            0, label="Light Stil aktivieren" if theme == "dark" else "Dark Stil aktivieren"
        )
        style.configure("TFrame", background=window)
        style.configure("TLabel", background=window, foreground=text)
        style.configure(
            "Settings.TMenubutton", background=window, foreground=text, arrowcolor=text,
            bordercolor=window, lightcolor=window, darkcolor=window,
        )
        style.map(
            "Settings.TMenubutton", background=[("active", selection), ("pressed", selection)],
            bordercolor=[("focus", palette.get("focus", border))],
        )
        style.configure(
            "TCombobox", fieldbackground=surface, foreground=text,
            background=palette["button"], arrowcolor=text, bordercolor=border,
            lightcolor=border, darkcolor=border, selectbackground=selection, selectforeground=text,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", surface), ("disabled", window)],
            foreground=[("disabled", palette["muted"])],
            background=[("active", selection), ("pressed", selection)],
            lightcolor=[("focus", border), ("pressed", border)],
            darkcolor=[("focus", border), ("pressed", border)],
            bordercolor=[("focus", palette.get("focus", text))],
        )
        style.configure(
            "Vertical.TScrollbar", background=palette["button"], troughcolor=surface,
            arrowcolor=text, bordercolor=border, lightcolor=border, darkcolor=border,
        )
        style.map("Vertical.TScrollbar", background=[("active", selection), ("pressed", selection)])
        status.configure(
            background=surface, foreground=text, highlightbackground=border,
            highlightcolor=palette.get("focus", border), selectbackground=selection, selectforeground=text,
        )
        # Ttk uses a classic Listbox to render the combobox popup.
        popup = targets.tk.call("ttk::combobox::PopdownWindow", targets)
        targets.tk.call(
            f"{popup}.f.l", "configure", "-background", surface, "-foreground", text,
            "-selectbackground", selection, "-selectforeground", text,
        )
        paint_buttons()
        update_windows_caption(root, theme)

    def apply_caption_on_map(event):
        if event.widget is root:
            update_windows_caption(root, theme)

    def toggle_theme():
        nonlocal theme
        theme = "light" if theme == "dark" else "dark"
        apply_theme()
        try:
            save_theme(SETTINGS_FILE, theme)
        except OSError as error:
            messagebox.showerror("Einstellungen", f"Speichern fehlgeschlagen. {error}", parent=root)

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

    def select_target(event=None):
        nonlocal monitor, monitor_generation, monitor_status, observed_state
        if event is not None:
            targets.selection_clear()
            if targets.focus_get() == targets:
                root.focus_set()
        stop_monitor()
        monitor_generation += 1
        generation = monitor_generation
        observed_state = None
        available_manual_groups.clear()
        command_canvas.yview_moveto(0)
        monitor_status = True
        paint_buttons()
        target_index = targets.current()
        if target_index < 0:
            command_heading.grid_remove()
            command_area.grid_remove()
            panel.rowconfigure(command_row, weight=0)
            show_mqtt_status("off")
            set_status("Bitte zuerst ein Projekt im Dropdown auswählen.")
            return
        command_heading.grid()
        command_area.grid()
        panel.rowconfigure(command_row, weight=2)
        broker = nodes[target_index].broker
        if broker is None:
            show_mqtt_status("off")
            set_status("Zum Senden auf einen Befehlsbutton klicken.")
            return
        show_mqtt_status("connecting")
        set_status("Verbindung zum MQTT-Broker wird aufgebaut …")
        monitor = ModeMonitor(broker, lambda update: monitor_events.put((generation, update)))
        try:
            monitor.start()
        except (OSError, ValueError, RuntimeError) as error:
            stop_monitor()
            show_mqtt_status("error")
            set_status(f"MQTT-Verbindung fehlgeschlagen. {error}")

    def update_monitor():
        nonlocal observed_state
        while True:
            try:
                generation, update = monitor_events.get_nowait()
            except Empty:
                break
            if generation != monitor_generation:
                continue
            if isinstance(update, NodeState):
                observed_state = update
                available_manual_groups.clear()
                if update.mode == 3:
                    available_manual_groups.add("Inverter")
                    available_manual_groups.update(f"Container {number}" for number in update.containers)
                if monitor_status:
                    set_status(f"MQTT meldet {MODE_NAMES[update.mode]} ({update.mode}).")
            elif isinstance(update, str):
                observed_state = None
                available_manual_groups.clear()
                show_mqtt_status("error")
                if monitor_status:
                    set_status(update)
            elif update is None:
                show_mqtt_status("connected")
                if monitor_status and observed_state is None:
                    set_status("MQTT verbunden. Warte auf den aktuellen Modus …")
            paint_buttons()

    def poll_monitor():
        nonlocal monitor_timer
        update_monitor()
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

    def send_selected(command, group):
        nonlocal active_command, command_started, command_confirmed
        nonlocal failed_command, flash_timer, monitor_status
        update_monitor()
        target_index = targets.current()
        if target_index < 0 or active_command is not None:
            return
        if group is not None and group not in available_manual_groups:
            return
        if flash_timer is not None:
            root.after_cancel(flash_timer)
            clear_failure()
        node = nodes[target_index]
        target_label = targets.get()
        expected_mode = COMMAND_MODES.get(command)
        events = Queue()
        command_started = monotonic()
        command_confirmed = False
        monitor_status = False
        active_command = command
        targets.configure(state="disabled")
        set_status(f"{command} wird vorbereitet …")
        paint_buttons()

        def wait_for_result():
            nonlocal active_command, command_confirmed, failed_command, flash_timer, observed_state
            try:
                while True:
                    event = events.get_nowait()
                    if isinstance(event, CommandResult):
                        break
                    if isinstance(event, NodeState):
                        observed_state = event
                        command_confirmed = expected_mode is not None and expected_mode.matches(event)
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

    command_heading = ttk.Label(panel, text="Befehle")
    command_heading.grid(sticky="w", pady=(14, 6))
    command_area = ttk.Frame(panel)
    command_row = panel.grid_size()[1]
    command_area.grid(row=command_row, column=0, sticky="nsew")
    panel.rowconfigure(command_row, weight=2)
    command_area.columnconfigure(0, weight=1)
    command_area.rowconfigure(0, weight=1)
    command_canvas = tk.Canvas(command_area, width=1, height=235, highlightthickness=0, yscrollincrement=24)
    command_canvas.grid(row=0, column=0, sticky="nsew")
    add_autohiding_scrollbar(command_canvas)
    command_list = ttk.Frame(command_canvas)
    command_list.columnconfigure((0, 1, 2), weight=1, uniform="command_columns")
    command_window = command_canvas.create_window(0, 0, window=command_list, anchor="nw")
    command_canvas.bind("<Configure>", lambda event: command_canvas.itemconfigure(command_window, width=event.width))
    command_list.bind("<Configure>", lambda _: command_canvas.configure(scrollregion=command_canvas.bbox(command_window)))

    def scroll_commands(event):
        command_canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    command_canvas.bind("<MouseWheel>", scroll_commands)
    command_list.bind("<MouseWheel>", scroll_commands)
    group_positions = {}
    for row, (command, label) in enumerate(commands):
        group = manual_command_group(command)
        parent = command_list
        if group is not None:
            inverter = group == "Inverter"
            columns = 3 if inverter else 1
            if group not in manual_panels:
                group_panel = ttk.Frame(command_list)
                group_panel.columnconfigure(tuple(range(columns)), weight=1, uniform="manual_buttons")
                group_row = len(commands) if inverter else len(commands) + 1
                group_column = 0 if inverter else int(group.removeprefix("Container ")) - 1
                group_panel.grid(
                    row=group_row, column=group_column, columnspan=columns,
                    sticky="new", padx=0 if inverter else (0, 6), pady=(8, 0),
                )
                heading = ttk.Label(group_panel, text=group)
                heading.grid(row=0, column=0, columnspan=columns, sticky="w", pady=(0, 4))
                heading.bind("<MouseWheel>", scroll_commands)
                group_panel.grid_remove()
                manual_panels[group] = group_panel
            parent = manual_panels[group]
            if inverter:
                label = label.removeprefix("Inverter auf ").removesuffix(" setzen")
            elif label.startswith(f"{group} "):
                label = label.removeprefix(f"{group} ")
                label = label[:1].upper() + label[1:]
        button = tk.Button(
            parent,
            text=label,
            command=lambda selected=command, command_group=group: send_selected(selected, command_group),
            anchor="w",
            padx=12,
            pady=6,
        )
        if group is None:
            button.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(0, 6))
        else:
            position = group_positions.get(group, 0)
            button_row, button_column = divmod(position, columns)
            button.grid(
                row=button_row + 1, column=button_column, sticky="ew",
                padx=(0, 6) if inverter else 0, pady=(0, 6),
            )
            group_positions[group] = position + 1
        button.bind("<MouseWheel>", scroll_commands)
        buttons.append((command, group, button))
    targets.bind("<<ComboboxSelected>>", select_target)
    status_panel = ttk.Frame(panel)
    status_row = panel.grid_size()[1]
    status_panel.grid(row=status_row, column=0, sticky="nsew", pady=(6, 0))
    panel.rowconfigure(status_row, weight=1)
    status_panel.rowconfigure(0, weight=1)
    status_panel.columnconfigure(0, weight=1)
    status = tk.Text(
        status_panel,
        width=1,
        height=4,
        wrap="word",
        font="TkDefaultFont",
        padx=6,
        pady=4,
        borderwidth=0,
        highlightthickness=1,
        state="disabled",
    )
    status.grid(row=0, column=0, sticky="nsew")
    add_autohiding_scrollbar(status)
    settings_menu.add_command(command=toggle_theme)
    root.bind("<Map>", apply_caption_on_map, add="+")
    apply_theme()
    root.update_idletasks()
    width, height = root.winfo_reqwidth(), root.winfo_reqheight()
    root.minsize(width, height)
    root.geometry(f"{width}x{height}")
    monitor_timer = root.after(100, poll_monitor)
    root.bind("<Destroy>", close_window, add="+")
    select_target()


def main():
    if sys.platform == "win32":
        from ctypes import WinDLL, wintypes

        # Give the GUI its own taskbar identity before Tk creates a window.
        set_app_id = WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = (wintypes.LPCWSTR,)
        set_app_id(WINDOWS_APP_ID)

    root = tk.Tk()
    root.withdraw()
    try:
        nodes = load_nodes(BASE_DIR.parent / ".env")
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
