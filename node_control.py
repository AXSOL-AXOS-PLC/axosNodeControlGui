import re
import shlex
import tkinter as tk
from ipaddress import ip_address
from pathlib import Path
from queue import Empty, Queue
from threading import Thread, Timer
from tkinter import messagebox, ttk
from uuid import uuid4

import paramiko
from dotenv import dotenv_values


BASE_DIR = Path(__file__).resolve().parent
COMMAND_FILE = "/home/configs/node/sshcommand"
TIMEOUT = 10


def load_config(path):
    with path.open(encoding="utf-8-sig") as file:
        config = dotenv_values(stream=file, interpolate=False)

    try:
        host = str(ip_address(config.get("NODE_IP") or ""))
    except ValueError:
        raise ValueError("NODE_IP in .env muss eine IPv4- oder IPv6-Adresse sein.") from None

    password = config.get("ROOT_PASSWORD")
    if not password:
        raise ValueError("ROOT_PASSWORD fehlt in .env oder ist leer.")
    return host, password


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


def send_command(host, password, command):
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


def show_controls(root, host, password, commands):
    root.title("Axos Node Control")
    root.resizable(False, False)
    panel = ttk.Frame(root, padding=18)
    panel.grid(sticky="nsew")
    result = Queue()
    status = tk.StringVar(value="Bitte einen Befehl auswählen.")

    ttk.Label(panel, text=f"Controller  {host}").grid(sticky="w")
    ttk.Label(panel, text="Befehl").grid(sticky="w", pady=(14, 3))
    choices = ttk.Combobox(
        panel,
        state="readonly",
        width=67,
        values=[f"{label} ({command})" for command, label in commands],
    )
    choices.grid(sticky="ew")

    def wait_for_result():
        try:
            status.set(result.get_nowait())
        except Empty:
            root.after(100, wait_for_result)
            return
        choices.configure(state="readonly")
        send_button.state(["!disabled"])

    def send_selected():
        command, _ = commands[choices.current()]
        choices.configure(state="disabled")
        send_button.state(["disabled"])
        status.set(f"{command} wird gesendet …")

        def worker():
            try:
                send_command(host, password, command)
            except paramiko.AuthenticationException:
                result.put("Anmeldung fehlgeschlagen. Root-Passwort und SSH-Zugang prüfen.")
            except (OSError, EOFError, paramiko.SSHException, RuntimeError) as error:
                detail = str(error) or "Keine Antwort vom Controller."
                result.put(f"Versand nicht bestätigt. {detail}")
            else:
                result.put(f"{command} wurde in der Befehlsdatei abgelegt.")

        Thread(target=worker, daemon=True).start()
        root.after(100, wait_for_result)

    send_button = ttk.Button(panel, text="Befehl senden", command=send_selected)
    send_button.grid(sticky="w", pady=(12, 12))
    send_button.state(["disabled"])
    choices.bind("<<ComboboxSelected>>", lambda _: send_button.state(["!disabled"]))
    ttk.Label(panel, textvariable=status, wraplength=500).grid(sticky="w")


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        host, password = load_config(BASE_DIR / ".env")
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

    show_controls(root, host, password, commands)
    root.deiconify()
    root.mainloop()


if __name__ == "__main__":
    main()
