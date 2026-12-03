# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)

"""
Start, stop and query the Easy DLNA Server service, the same way on every
system. The tray (Windows) and the menu bar app (macOS) use this module.

  Windows  the service EasyDLNAServer, through win32service
  macOS    the LaunchAgent com.devaser.easydlna, through launchctl
           (see launchd_service.py)

Both backends offer the same two operations:

  get_state()       "Running", "Stopped", "Starting", "Stopping",
                    "Paused", "Not installed", "Unavailable" or "Unknown"
  control(action)   action is "start" or "stop"; returns (success, message)

The module level get_service_state() and control_service(action) use the
backend of the current system.
"""

import subprocess
import sys
import time

from process_env import clean_environment


SERVICE_NAME = "EasyDLNAServer"

# Seconds to wait for the service to reach the requested state.
SERVICE_TIMEOUT = 30

# Seconds before a launchctl query is given up.
COMMAND_TIMEOUT = 15

# Seconds before a launchctl start or stop is given up. "kickstart" waits
# while launchd holds back a service that was started again too soon (its
# ThrottleInterval), so it needs more time than a query.
CONTROL_TIMEOUT = 90

POLL_INTERVAL = 0.5

ERROR_SERVICE_DOES_NOT_EXIST = 1060


# ---------------------------------------------------------
# WINDOWS
# ---------------------------------------------------------

class WindowsBackend:

    def __init__(self, service_name=SERVICE_NAME):

        self._name = service_name

    def _open(self, access):

        import win32service

        manager_handle = win32service.OpenSCManager(
            None,
            None,
            win32service.SC_MANAGER_CONNECT
        )

        try:

            service_handle = win32service.OpenService(
                manager_handle,
                self._name,
                access
            )

            return manager_handle, service_handle

        except Exception:

            win32service.CloseServiceHandle(manager_handle)

            raise

    @staticmethod
    def _close(manager_handle, service_handle):

        import win32service

        for handle in (service_handle, manager_handle):

            if handle is None:
                continue

            try:
                win32service.CloseServiceHandle(handle)
            except Exception:
                pass

    @staticmethod
    def _is_not_installed(error):

        if getattr(error, "winerror", None) == ERROR_SERVICE_DOES_NOT_EXIST:
            return True

        arguments = getattr(error, "args", None)

        return bool(arguments) and arguments[0] == ERROR_SERVICE_DOES_NOT_EXIST

    def get_state(self):

        import win32service

        manager_handle = None
        service_handle = None

        try:

            manager_handle, service_handle = self._open(
                win32service.SERVICE_QUERY_STATUS
            )

            status = win32service.QueryServiceStatus(service_handle)

            states = {
                win32service.SERVICE_STOPPED: "Stopped",
                win32service.SERVICE_START_PENDING: "Starting",
                win32service.SERVICE_STOP_PENDING: "Stopping",
                win32service.SERVICE_RUNNING: "Running",
                win32service.SERVICE_CONTINUE_PENDING: "Starting",
                win32service.SERVICE_PAUSE_PENDING: "Stopping",
                win32service.SERVICE_PAUSED: "Paused"
            }

            return states.get(status[1], "Unknown")

        except Exception as error:

            if self._is_not_installed(error):
                return "Not installed"

            return "Unavailable"

        finally:

            self._close(manager_handle, service_handle)

    def control(self, action):

        import win32service

        manager_handle = None
        service_handle = None

        try:

            if action == "start":

                access = (
                    win32service.SERVICE_QUERY_STATUS
                    | win32service.SERVICE_START
                )

                expected_state = win32service.SERVICE_RUNNING

            elif action == "stop":

                access = (
                    win32service.SERVICE_QUERY_STATUS
                    | win32service.SERVICE_STOP
                )

                expected_state = win32service.SERVICE_STOPPED

            else:

                return False, "Unknown service operation."

            manager_handle, service_handle = self._open(access)

            status = win32service.QueryServiceStatus(service_handle)

            current_state = status[1]

            if action == "start":

                if current_state == win32service.SERVICE_RUNNING:
                    return True, "The server is already running."

                if current_state != win32service.SERVICE_STOPPED:
                    return False, "The service is not stopped."

                win32service.StartService(service_handle, [])

            else:

                if current_state == win32service.SERVICE_STOPPED:
                    return True, "The server is already stopped."

                if current_state != win32service.SERVICE_RUNNING:
                    return False, "The service is not running."

                win32service.ControlService(
                    service_handle,
                    win32service.SERVICE_CONTROL_STOP
                )

            for _ in range(int(SERVICE_TIMEOUT / POLL_INTERVAL)):

                status = win32service.QueryServiceStatus(service_handle)

                if status[1] == expected_state:

                    if action == "start":
                        return True, "Easy DLNA Server started successfully."

                    return True, "Easy DLNA Server stopped successfully."

                time.sleep(POLL_INTERVAL)

            return False, "The service operation timed out."

        except Exception as error:

            return False, str(error)

        finally:

            self._close(manager_handle, service_handle)


# ---------------------------------------------------------
# MACOS
# ---------------------------------------------------------

class MacOSBackend:

    """
    The service is a user LaunchAgent. "stop" sends SIGTERM, which makes the
    server exit cleanly, so launchd does not start it again (see KeepAlive
    in launchd_service.py). The agent stays loaded, so "start" is a kickstart.
    If it is not loaded (after a bootout), "start" loads it again.
    """

    def __init__(self, run=subprocess.run, sleep=time.sleep):

        self._run = run
        self._sleep = sleep

    def _launchctl(self, command, timeout=COMMAND_TIMEOUT):

        return self._run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            env=clean_environment()
        )

    def _raw_state(self):
        """'running', 'loaded (not running)' or 'not loaded'."""

        import launchd_service

        result = self._launchctl(
            ["launchctl", "print", launchd_service.target()]
        )

        return launchd_service.state_from_print(
            result.returncode,
            result.stdout
        )

    def get_state(self):

        import launchd_service

        if not launchd_service.is_installed():
            return "Not installed"

        try:
            raw = self._raw_state()

        except (OSError, subprocess.SubprocessError):
            return "Unavailable"

        return "Running" if raw == "running" else "Stopped"

    def _wait_for(self, expected):

        for _ in range(int(SERVICE_TIMEOUT / POLL_INTERVAL)):

            if self.get_state() == expected:
                return True

            self._sleep(POLL_INTERVAL)

        return False

    def control(self, action):

        import launchd_service

        if action not in ("start", "stop"):
            return False, "Unknown service operation."

        try:

            if not launchd_service.is_installed():
                return False, "Easy DLNA Server service is not installed."

            raw = self._raw_state()

            if action == "start":

                if raw == "running":
                    return True, "The server is already running."

                if raw == "not loaded":
                    command = launchd_service.bootstrap_command()
                else:
                    command = launchd_service.control_command("start")

                expected = "Running"

            else:

                if raw != "running":
                    return True, "The server is already stopped."

                command = launchd_service.control_command("stop")

                expected = "Stopped"

            result = self._launchctl(command, CONTROL_TIMEOUT)

            if result.returncode != 0:

                detail = (result.stderr or result.stdout or "").strip()

                return False, (
                    f"launchctl failed ({result.returncode})"
                    + (f": {detail}" if detail else ".")
                )

            if not self._wait_for(expected):
                return False, "The service operation timed out."

            if action == "start":
                return True, "Easy DLNA Server started successfully."

            return True, "Easy DLNA Server stopped successfully."

        except (OSError, subprocess.SubprocessError) as error:

            return False, str(error)


# ---------------------------------------------------------
# BACKEND OF THE CURRENT SYSTEM
# ---------------------------------------------------------

_backend = None


def get_backend():

    global _backend

    if _backend is None:

        if sys.platform == "darwin":
            _backend = MacOSBackend()

        elif sys.platform.startswith("win"):
            _backend = WindowsBackend()

        else:
            raise RuntimeError(
                "Service control is only available on Windows and macOS."
            )

    return _backend


def get_service_state():

    try:
        return get_backend().get_state()
    except RuntimeError:
        return "Unavailable"


def control_service(action):

    try:
        return get_backend().control(action)
    except RuntimeError as error:
        return False, str(error)
