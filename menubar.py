# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)
#
# Easy DLNA Server - macOS menu bar application.
#
# The macOS counterpart of tray.py: it installs, starts and stops the
# LaunchAgent, scans the library, opens Settings and shows the service log.
# The service itself is controlled through service_control.py.
#
# NOTE: the data directory comes from platform_paths.py, the same one used by
# the service, so the logs and the lock file are in the same place.

import fcntl
import os
import plistlib
import re
import signal
import subprocess
import sys
import threading
import time

from pathlib import Path

import pystray

from PIL import Image, ImageDraw

import launchd_service

from platform_paths import get_data_dir
from process_env import clean_environment
from scan_lock import SCAN_BUSY_EXIT_CODE
from service_control import control_service, get_service_state


# ---------------------------------------------------------
# APPLICATION PATHS
# ---------------------------------------------------------

FROZEN = getattr(sys, "frozen", False)

BASE_DIR = (
    Path(sys.executable).resolve().parent
    if FROZEN
    else Path(__file__).resolve().parent
)

# Settings is a separate program. In the application bundle it is next to
# this one; from source it is settings_window.py.
SETTINGS_EXECUTABLE = BASE_DIR / "easydlna-settings"
SETTINGS_SCRIPT = BASE_DIR / "settings_window.py"

# Where the packages install the "easydlna" command. An application started
# from Finder has a short PATH, so these are tried after the PATH.
EASYDLNA_COMMAND_CANDIDATES = (
    "/usr/local/bin/easydlna",
    "/usr/local/lib/easydlna/easydlna"
)


# ---------------------------------------------------------
# DATA PATHS
# ---------------------------------------------------------

DATA_DIR = get_data_dir()

LOG_DIR = DATA_DIR / "logs"

SCAN_LOG_FILE = LOG_DIR / "scan.log"
MENUBAR_LOG_FILE = LOG_DIR / "menubar.log"

LOCK_FILE = DATA_DIR / "menubar.lock"

# Created the first time the menu bar application runs.
FIRST_RUN_FILE = DATA_DIR / "config" / "menubar_first_run.txt"

# The service writes its log where launchd sends its output.
SERVICE_LOG_FILE = launchd_service.log_path()


# ---------------------------------------------------------
# SETTINGS OF THE MENU BAR
# ---------------------------------------------------------

MONITOR_INTERVAL = 3

# Seconds to wait for the Settings window to close by itself
# before it is forced to close.
SETTINGS_CLOSE_TIMEOUT = 5

# Seconds to wait for "easydlna install-service".
INSTALL_TIMEOUT = 60

# The menu bar application is started at login by its own LaunchAgent.
LOGIN_LABEL = "com.devaser.easydlna.menubar"

# The menu bar log is emptied when it grows over this size (bytes).
MAX_LOG_SIZE = 200 * 1024


# ---------------------------------------------------------
# GLOBAL STATE
# ---------------------------------------------------------

EXIT_EVENT = threading.Event()

SERVICE_ACTION_LOCK = threading.Lock()
SCAN_ACTION_LOCK = threading.Lock()
SCAN_PROCESS_LOCK = threading.Lock()
SETTINGS_PROCESS_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()
LOG_LOCK = threading.Lock()

SCAN_PROCESS = None
SETTINGS_PROCESS = None

# Last state read by the monitor thread. The menu of macOS is built by the
# main thread, which must not wait for launchctl, so it shows this value.
SERVICE_STATE = "Unknown"

# Keeps the lock file open (and so locked) while the application runs.
LOCK_HANDLE = None


# ---------------------------------------------------------
# LOG
# ---------------------------------------------------------

def log(message):

    """
    Writes a line to menubar.log (and to the console). It helps to find out
    why something did not work, because the notifications are easy to miss.
    """

    line = time.strftime("%Y-%m-%d %H:%M:%S ") + message

    print(line, flush=True)

    try:

        with LOG_LOCK:

            LOG_DIR.mkdir(parents=True, exist_ok=True)

            if (
                MENUBAR_LOG_FILE.is_file()
                and MENUBAR_LOG_FILE.stat().st_size > MAX_LOG_SIZE
            ):
                MENUBAR_LOG_FILE.write_text("", encoding="utf-8")

            with open(
                MENUBAR_LOG_FILE,
                "a",
                encoding="utf-8"
            ) as file:
                file.write(line + "\n")

    except OSError:
        pass


# ---------------------------------------------------------
# SINGLE INSTANCE
# ---------------------------------------------------------

def acquire_single_instance():

    """
    Returns False if another menu bar application of this user is already
    running. The system releases the lock when the process ends.
    """

    global LOCK_HANDLE

    try:

        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)

        handle = open(LOCK_FILE, "a")

        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

        except OSError:
            handle.close()
            return False

        LOCK_HANDLE = handle

    except OSError:
        # If the lock cannot be created, run without it.
        pass

    return True


# ---------------------------------------------------------
# SERVICE STATE
# ---------------------------------------------------------

def read_service_state():

    global SERVICE_STATE

    state = get_service_state()

    with STATE_LOCK:
        SERVICE_STATE = state

    return state


def cached_service_state():

    with STATE_LOCK:
        return SERVICE_STATE


# ---------------------------------------------------------
# NOTIFICATIONS AND REFRESH
# ---------------------------------------------------------

def applescript_text(text):

    return (
        '"'
        + str(text).replace("\\", "\\\\").replace('"', '\\"')
        + '"'
    )


def notify(icon, message):

    """
    Shows a notification. The notification of pystray is not reliable on
    macOS, so the system one is used (through osascript) and the one of
    pystray only if that fails.
    """

    log(f"[NOTIFY] {message}")

    def worker():

        try:

            result = subprocess.run(
                [
                    "osascript",
                    "-e",
                    "display notification "
                    + applescript_text(message)
                    + " with title "
                    + applescript_text("Easy DLNA Server")
                ],
                capture_output=True,
                timeout=10,
                env=clean_environment()
            )

            if result.returncode == 0:
                return

        except Exception:
            pass

        try:

            icon.notify(
                message,
                "Easy DLNA Server"
            )

        except Exception:
            pass

    threading.Thread(
        target=worker,
        daemon=True
    ).start()


def on_main_thread(function, *arguments):

    """
    Runs a function in the main thread. macOS only allows the menu bar icon
    to be changed from there, and changing it from the other threads (the
    service actions and the monitor) can leave the application hung.
    """

    try:

        from PyObjCTools import AppHelper

        AppHelper.callAfter(function, *arguments)

    except Exception:

        function(*arguments)


def apply_state(icon, state):

    try:

        icon.title = "Easy DLNA Server - " + state

        icon.update_menu()

    except Exception:
        pass


def refresh_icon(icon):

    if EXIT_EVENT.is_set():
        return

    try:
        state = read_service_state()
    except Exception:
        return

    on_main_thread(apply_state, icon, state)


# ---------------------------------------------------------
# INSTALL, START AND STOP THE SERVICE
# ---------------------------------------------------------

def easydlna_command():

    """The installed "easydlna" command, which has the other commands."""

    from shutil import which

    found = which("easydlna")

    candidates = ([found] if found else []) + list(
        EASYDLNA_COMMAND_CANDIDATES
    )

    for candidate in candidates:

        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate

    raise FileNotFoundError(
        "The easydlna command was not found. "
        "Install the Easy DLNA Server package."
    )


def install_service():

    """
    Installs the LaunchAgent of the server, as "easydlna install-service"
    does, so nobody has to use Terminal. Returns (success, message).
    """

    try:

        if FROZEN:
            command = [easydlna_command(), "install-service"]
        else:
            command = [
                sys.executable,
                str(BASE_DIR / "easydlna.py"),
                "install-service"
            ]

        log("[SERVICE] Installing the service: " + " ".join(command))

        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=INSTALL_TIMEOUT,
            env=clean_environment()
        )

    except (OSError, subprocess.SubprocessError) as error:

        log(f"[SERVICE] Install failed: {error}")

        return False, f"Could not install the service: {error}"

    output = ((result.stdout or "") + (result.stderr or "")).strip()

    if output:
        log("[SERVICE] " + output.replace("\n", " | "))

    if result.returncode != 0:

        last_line = output.splitlines()[-1] if output else ""

        return False, (
            f"Could not install the service (code {result.returncode}). "
            f"{last_line}"
        ).strip()

    return True, "Easy DLNA Server service installed."


def service_definition_outdated():

    """
    True if the installed LaunchAgent was written by an older version (for
    example with a longer ThrottleInterval, which makes starting it again
    wait up to a minute).
    """

    if not launchd_service.is_installed():
        return False

    current = launchd_service.installed_throttle_interval()

    return current is not None and current != launchd_service.THROTTLE_INTERVAL


def refresh_service_definition():

    """
    Writes the LaunchAgent again with the current settings. The service is
    stopped first, because the installer does not reload a service whose
    port is in use. Returns (success, message).
    """

    log("[SERVICE] The installed service is from an older version: updating it")

    if get_service_state() == "Running":

        success, message = control_service("stop")

        log(f"[SERVICE] Stop before updating: {success} - {message}")

    success, message = install_service()

    if success:
        message = "Easy DLNA Server service updated."

    return success, message


def start_service():

    """
    Starts the service; installs it first if it is not installed yet.
    Returns (success, message).
    """

    state = get_service_state()

    log(f"[SERVICE] Start requested (state: {state})")

    installed_now = False

    if state == "Not installed":

        success, message = install_service()

        if not success:
            return False, message

        installed_now = True

    success, message = control_service("start")

    log(f"[SERVICE] Start result: {success} - {message}")

    if success and installed_now:
        message = "Easy DLNA Server service installed and started."

    return success, message


def stop_service():

    log(f"[SERVICE] Stop requested (state: {get_service_state()})")

    success, message = control_service("stop")

    log(f"[SERVICE] Stop result: {success} - {message}")

    return success, message


def run_service_action(icon, action):

    if EXIT_EVENT.is_set():
        return

    if not SERVICE_ACTION_LOCK.acquire(blocking=False):

        notify(
            icon,
            "Another service operation is already in progress."
        )

        return

    def worker():

        try:

            if action == "start":
                success, message = start_service()
            else:
                success, message = stop_service()

        except Exception as error:

            log(f"[SERVICE] Error: {error!r}")

            success = False
            message = str(error)

        finally:

            SERVICE_ACTION_LOCK.release()

        if EXIT_EVENT.is_set():
            return

        notify(icon, message)
        refresh_icon(icon)

    threading.Thread(
        target=worker,
        daemon=True
    ).start()


def start_server(icon, item):

    run_service_action(
        icon,
        "start"
    )


def stop_server(icon, item):

    run_service_action(
        icon,
        "stop"
    )


# ---------------------------------------------------------
# AUTOMATIC SERVICE START WHEN THE MENU BAR OPENS
# ---------------------------------------------------------

def auto_start_service(icon):

    if EXIT_EVENT.is_set():
        return

    if not SERVICE_ACTION_LOCK.acquire(blocking=False):
        return

    def worker():

        should_notify = False
        message = ""

        try:

            state = read_service_state()

            log(f"[SERVICE] Menu bar started (state: {state})")

            if service_definition_outdated():

                should_notify = True

                success, message = refresh_service_definition()

                state = read_service_state()

            # Not installed: this is the first time (the package does not
            # install the service), so install it and start it.
            if state in ("Stopped", "Not installed"):

                should_notify = True

                success, message = start_service()

        except Exception as error:

            log(f"[SERVICE] Error: {error!r}")

            should_notify = True
            message = str(error)

        finally:

            SERVICE_ACTION_LOCK.release()

        if EXIT_EVENT.is_set():
            return

        if should_notify:
            notify(icon, message)

        refresh_icon(icon)

    threading.Thread(
        target=worker,
        daemon=True
    ).start()


# ---------------------------------------------------------
# START AT LOGIN
# ---------------------------------------------------------

def login_plist_path():

    return Path.home() / "Library" / "LaunchAgents" / f"{LOGIN_LABEL}.plist"


def login_program_arguments():

    """The command that opens this application when the user logs in."""

    executable = Path(sys.executable).resolve()

    if FROZEN:

        for parent in executable.parents:

            if parent.suffix == ".app":
                return ["/usr/bin/open", "-a", str(parent)]

        return [str(executable)]

    return [sys.executable, str(Path(__file__).resolve())]


def login_item_enabled():

    try:
        return login_plist_path().is_file()
    except OSError:
        return False


def set_login_item(enabled):

    """Creates or removes the LaunchAgent that starts this application."""

    path = login_plist_path()

    if enabled:

        path.parent.mkdir(parents=True, exist_ok=True)

        path.write_bytes(
            plistlib.dumps({
                "Label": LOGIN_LABEL,
                "ProgramArguments": login_program_arguments(),
                "RunAtLoad": True,
                "LimitLoadToSessionType": "Aqua",
                "ProcessType": "Interactive"
            })
        )

        path.chmod(0o644)

        log(f"[LOGIN] Start at login enabled: {path}")

        return

    try:
        path.unlink()
    except FileNotFoundError:
        pass

    log("[LOGIN] Start at login disabled.")


def toggle_login_item(icon, item):

    try:

        enable = not login_item_enabled()

        set_login_item(enable)

        notify(
            icon,
            "Easy DLNA Server will start when you log in."
            if enable
            else "Easy DLNA Server will not start when you log in."
        )

        on_main_thread(apply_state, icon, cached_service_state())

    except OSError as error:

        notify(
            icon,
            f"Could not change start at login: {error}"
        )


def login_item_checked(item):

    return login_item_enabled()


def first_run_setup():

    """
    The first time this application runs, it is set to start at login (it can
    be turned off in the menu). Afterwards the choice of the user is kept.
    """

    try:

        if FIRST_RUN_FILE.exists():
            return

        FIRST_RUN_FILE.parent.mkdir(parents=True, exist_ok=True)
        FIRST_RUN_FILE.write_text("done\n", encoding="utf-8")

        if not login_item_enabled():
            set_login_item(True)

    except OSError as error:
        log(f"[LOGIN] Could not set start at login: {error}")


# ---------------------------------------------------------
# SETTINGS
# ---------------------------------------------------------

def launch_settings():

    """
    Starts the Settings application and keeps a reference to it so it
    can be closed when the menu bar application exits.

    Returns True if a new instance was started, or False if Settings
    is already open or the application is exiting.
    """

    global SETTINGS_PROCESS

    with SETTINGS_PROCESS_LOCK:

        if EXIT_EVENT.is_set():
            return False

        if (
            SETTINGS_PROCESS is not None
            and SETTINGS_PROCESS.poll() is None
        ):
            return False

        if FROZEN:

            if not SETTINGS_EXECUTABLE.is_file():

                raise FileNotFoundError(
                    f"Settings application not found: "
                    f"{SETTINGS_EXECUTABLE}"
                )

            command = [
                str(SETTINGS_EXECUTABLE)
            ]

        else:

            if not SETTINGS_SCRIPT.is_file():

                raise FileNotFoundError(
                    f"Settings script not found: "
                    f"{SETTINGS_SCRIPT}"
                )

            command = [
                sys.executable,
                str(SETTINGS_SCRIPT)
            ]

        SETTINGS_PROCESS = subprocess.Popen(
            command,
            cwd=str(BASE_DIR),
            close_fds=True,
            env=clean_environment()
        )

        return True


def open_settings(icon, item):

    if EXIT_EVENT.is_set():
        return

    try:

        if not launch_settings():

            notify(
                icon,
                "Settings is already open."
            )

    except Exception as error:

        log(f"[SETTINGS] Error: {error!r}")

        notify(
            icon,
            f"Could not open settings: {error}"
        )


def stop_settings_process():

    """
    Closes Settings if it is open: first by asking it to end (SIGTERM),
    and by force if it does not close within SETTINGS_CLOSE_TIMEOUT seconds.
    """

    global SETTINGS_PROCESS

    with SETTINGS_PROCESS_LOCK:

        process = SETTINGS_PROCESS
        SETTINGS_PROCESS = None

    if process is None or process.poll() is not None:
        return

    try:
        process.terminate()
    except Exception:
        return

    deadline = time.monotonic() + SETTINGS_CLOSE_TIMEOUT

    while time.monotonic() < deadline:

        if process.poll() is not None:
            return

        time.sleep(0.5)

    try:
        process.kill()
        process.wait(timeout=5)
    except Exception:
        pass


# ---------------------------------------------------------
# SERVICE LOG
# ---------------------------------------------------------

def open_log(icon, item):

    try:

        if not SERVICE_LOG_FILE.is_file():

            notify(
                icon,
                "The service log does not exist yet."
            )

            return

        # "open" shows the file with the application chosen for .log files.
        subprocess.Popen(
            ["open", str(SERVICE_LOG_FILE)],
            env=clean_environment()
        )

    except Exception as error:

        notify(
            icon,
            f"Could not open service log: {error}"
        )


# ---------------------------------------------------------
# LIBRARY SCANNER
# ---------------------------------------------------------

def append_scan_log(output):

    LOG_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    with open(
        SCAN_LOG_FILE,
        "a",
        encoding="utf-8"
    ) as log_file:

        log_file.write(output)

        if not output.endswith("\n"):
            log_file.write("\n")

        log_file.write("\n")


def execute_scan():

    if FROZEN:
        command = [easydlna_command(), "scan"]
    else:
        command = [
            sys.executable,
            str(BASE_DIR / "easydlna.py"),
            "scan"
        ]

    global SCAN_PROCESS

    with SCAN_PROCESS_LOCK:

        if EXIT_EVENT.is_set():
            return None, "Scan cancelled."

        process = subprocess.Popen(
            command,
            cwd=str(BASE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=clean_environment()
        )

        SCAN_PROCESS = process

    try:

        output, _ = process.communicate()

        append_scan_log(output)

        if process.returncode == SCAN_BUSY_EXIT_CODE:

            return None, "another library scan is already running."

        if "No valid shared folders" in output:

            return None, (
                "there are no shared folders to scan. "
                "Add one in Settings."
            )

        if process.returncode != 0:

            return None, (
                f"Scanner exited with code {process.returncode}."
            )

        match = re.search(
            r"Scan completed:\s*(\d+)\s*videos,\s*"
            r"(\d+)\s*subtitles,\s*(\d+)\s*errors",
            output,
            re.IGNORECASE
        )

        if match is None:

            return None, (
                "The scanner finished, but its results "
                "could not be identified. Check scan.log."
            )

        videos = int(match.group(1))
        subtitles = int(match.group(2))
        errors = int(match.group(3))

        return (
            (videos, subtitles, errors),
            None
        )

    finally:

        with SCAN_PROCESS_LOCK:

            if SCAN_PROCESS is process:
                SCAN_PROCESS = None


def scan_library(icon, item):

    if EXIT_EVENT.is_set():
        return

    if not SCAN_ACTION_LOCK.acquire(blocking=False):

        notify(
            icon,
            "A library scan is already in progress."
        )

        return

    notify(
        icon,
        "Library scan started. This may take some time."
    )

    def worker():

        try:

            result, error = execute_scan()

            if EXIT_EVENT.is_set():
                return

            if error:

                notify(
                    icon,
                    f"Library scan failed: {error}"
                )

            elif result is not None:

                videos, subtitles, errors = result

                notify(
                    icon,
                    f"Scan completed: {videos} videos, "
                    f"{subtitles} subtitles, "
                    f"{errors} errors."
                )

        except Exception as error:

            log(f"[SCAN] Error: {error!r}")

            if not EXIT_EVENT.is_set():

                notify(
                    icon,
                    f"Library scan failed: {error}"
                )

        finally:

            SCAN_ACTION_LOCK.release()

        refresh_icon(icon)

    threading.Thread(
        target=worker,
        daemon=True
    ).start()


# ---------------------------------------------------------
# EXIT
# ---------------------------------------------------------

def exit_application(icon, item):

    EXIT_EVENT.set()


def stop_scan_process():

    global SCAN_PROCESS

    with SCAN_PROCESS_LOCK:

        process = SCAN_PROCESS

        if process is None:
            return

        try:

            if process.poll() is None:
                process.terminate()

        except Exception:
            pass

    try:

        process.wait(timeout=5)

    except subprocess.TimeoutExpired:

        try:

            process.kill()
            process.wait(timeout=5)

        except Exception:
            pass

    except Exception:
        pass


def watch_for_shutdown(icon):

    EXIT_EVENT.wait()

    # Remove the icon right away; the child applications may take
    # a few seconds to close.
    try:
        icon.visible = False
    except Exception:
        pass

    stop_scan_process()
    stop_settings_process()

    try:
        icon.stop()
    except Exception:
        pass

    threading.Event().wait(0.5)

    os._exit(0)


# ---------------------------------------------------------
# MENU BAR ICON
# ---------------------------------------------------------

def create_icon_image():

    image = Image.new(
        "RGBA",
        (64, 64),
        (0, 0, 0, 0)
    )

    draw = ImageDraw.Draw(image)

    draw.rounded_rectangle(
        (3, 3, 61, 61),
        radius=13,
        fill=(30, 90, 160, 255)
    )

    draw.rounded_rectangle(
        (12, 13, 52, 42),
        radius=4,
        fill=(255, 255, 255, 255)
    )

    draw.rounded_rectangle(
        (16, 17, 48, 38),
        radius=2,
        fill=(35, 55, 75, 255)
    )

    draw.rectangle(
        (29, 42, 35, 48),
        fill=(255, 255, 255, 255)
    )

    draw.rounded_rectangle(
        (22, 48, 42, 52),
        radius=2,
        fill=(255, 255, 255, 255)
    )

    draw.ellipse(
        (43, 43, 57, 57),
        fill=(40, 190, 100, 255)
    )

    return image


def get_status_text(item):

    return (
        f"Service status: {cached_service_state()}"
    )


def scan_enabled(item):

    return (
        not SCAN_ACTION_LOCK.locked()
        and not EXIT_EVENT.is_set()
    )


# ---------------------------------------------------------
# MONITORING
# ---------------------------------------------------------

def monitor_server(icon):

    last_state = None

    while not EXIT_EVENT.wait(MONITOR_INTERVAL):

        try:

            state = read_service_state()

            if state != last_state:

                last_state = state

                on_main_thread(apply_state, icon, state)

        except Exception:
            pass


def setup_icon(icon):

    icon.visible = True

    threading.Thread(
        target=monitor_server,
        args=(icon,),
        daemon=True
    ).start()

    threading.Thread(
        target=watch_for_shutdown,
        args=(icon,),
        daemon=True
    ).start()

    # The first time, start at login (it can be turned off in the menu).
    first_run_setup()

    # Install the service if needed, and start it.
    auto_start_service(icon)


# ---------------------------------------------------------
# MAIN
# ---------------------------------------------------------

def main():

    if sys.platform != "darwin":

        raise RuntimeError(
            "Easy DLNA Server menu bar application requires macOS."
        )

    if not acquire_single_instance():

        print(
            "[MENUBAR] Easy DLNA Server menu bar is already running.",
            flush=True
        )

        return

    EXIT_EVENT.clear()

    signal.signal(
        signal.SIGINT,
        lambda signum, frame: EXIT_EVENT.set()
    )

    menu = pystray.Menu(

        pystray.MenuItem(
            get_status_text,
            lambda icon, item: None,
            enabled=False
        ),

        pystray.Menu.SEPARATOR,

        pystray.MenuItem(
            "Start server",
            start_server
        ),

        pystray.MenuItem(
            "Stop server",
            stop_server
        ),

        pystray.MenuItem(
            "Scan and update library",
            scan_library,
            enabled=scan_enabled
        ),

        pystray.Menu.SEPARATOR,

        pystray.MenuItem(
            "Settings",
            open_settings
        ),

        pystray.MenuItem(
            "Open service log",
            open_log
        ),

        pystray.MenuItem(
            "Start at login",
            toggle_login_item,
            checked=login_item_checked
        ),

        pystray.Menu.SEPARATOR,

        pystray.MenuItem(
            "Quit",
            exit_application
        )
    )

    icon = pystray.Icon(
        "EasyDLNAServer",
        create_icon_image(),
        "Easy DLNA Server",
        menu
    )

    try:

        icon.run(
            setup=setup_icon
        )

    finally:

        EXIT_EVENT.set()


if __name__ == "__main__":

    try:

        main()

    except Exception as error:

        EXIT_EVENT.set()

        raise RuntimeError(
            f"Easy DLNA Server menu bar error: {error}"
        ) from error
