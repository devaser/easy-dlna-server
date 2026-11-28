# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)
#
# Easy DLNA Server - macOS menu bar application.
#
# The macOS counterpart of tray.py: it starts and stops the LaunchAgent,
# scans the library, opens Settings and shows the service log. The service
# itself is controlled through service_control.py.
#
# NOTE: the data directory comes from platform_paths.py, the same one used by
# the service, so the logs and the lock file are in the same place.

import fcntl
import os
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
# this one; from source it is shared_folders.py.
SETTINGS_EXECUTABLE = BASE_DIR / "easydlna-settings"
SETTINGS_SCRIPT = BASE_DIR / "shared_folders.py"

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

LOCK_FILE = DATA_DIR / "menubar.lock"

# The service writes its log where launchd sends its output.
SERVICE_LOG_FILE = launchd_service.log_path()


# ---------------------------------------------------------
# SETTINGS OF THE MENU BAR
# ---------------------------------------------------------

MONITOR_INTERVAL = 3

# Seconds to wait for the Settings window to close by itself
# before it is forced to close.
SETTINGS_CLOSE_TIMEOUT = 5


# ---------------------------------------------------------
# GLOBAL STATE
# ---------------------------------------------------------

EXIT_EVENT = threading.Event()

SERVICE_ACTION_LOCK = threading.Lock()
SCAN_ACTION_LOCK = threading.Lock()
SCAN_PROCESS_LOCK = threading.Lock()
SETTINGS_PROCESS_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()

SCAN_PROCESS = None
SETTINGS_PROCESS = None

# The menu is built by the main thread, which must not wait for launchctl,
# so it shows the last state read by the monitor thread.
SERVICE_STATE = "Unknown"

# Keeps the lock file open (and so locked) while the application runs.
LOCK_HANDLE = None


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

def notify(icon, message):

    try:

        icon.notify(
            message,
            "Easy DLNA Server"
        )

    except Exception:
        pass


def refresh_icon(icon):

    if EXIT_EVENT.is_set():
        return

    try:

        icon.title = (
            "Easy DLNA Server - "
            + read_service_state()
        )

        icon.update_menu()

    except Exception:
        pass


# ---------------------------------------------------------
# SERVICE START / STOP ACTIONS
# ---------------------------------------------------------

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

            success, message = control_service(action)

        except Exception as error:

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

            if state == "Stopped":

                should_notify = True

                success, message = control_service(
                    "start"
                )

            elif state == "Not installed":

                should_notify = True
                message = (
                    "Easy DLNA Server service is not installed. "
                    "Run: easydlna setup"
                )

        except Exception as error:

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

def easydlna_command():

    """The installed "easydlna" command, which has the "scan" command."""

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


def append_scan_log(output):

    LOG_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    with open(
        SCAN_LOG_FILE,
        "a",
        encoding="utf-8"
    ) as log:

        log.write(output)

        if not output.endswith("\n"):
            log.write("\n")

        log.write("\n")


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


def start_enabled(item):

    return (
        cached_service_state() == "Stopped"
        and not SERVICE_ACTION_LOCK.locked()
        and not EXIT_EVENT.is_set()
    )


def stop_enabled(item):

    return (
        cached_service_state() == "Running"
        and not SERVICE_ACTION_LOCK.locked()
        and not EXIT_EVENT.is_set()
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

                icon.title = "Easy DLNA Server - " + state
                icon.update_menu()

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

    # Start the service automatically when the menu bar application opens.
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
            start_server,
            enabled=start_enabled
        ),

        pystray.MenuItem(
            "Stop server",
            stop_server,
            enabled=stop_enabled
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
