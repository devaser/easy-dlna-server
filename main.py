# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)

import asyncio
import os
import threading

import app_version
import power

from app_settings import get_http_port
from database.db import CONFIG_FILE, initialize, get_shared_folders
from media.mkv_patches import run_forever as analyse_mkv_files
from media.scanner import scan_library
from server.http_server import start_http_server
from server.device import DEVICE_UUID
from server.ssdp import start_ssdp


SERVER_NAME = "Easy DLNA Server"
SERVER_VERSION = app_version.__version__

# Seconds between checks of shared_folders.json while the server runs.
FOLDERS_CHECK_INTERVAL = 5


def config_signature():
    """Changes whenever shared_folders.json is replaced or edited."""

    try:
        info = os.stat(CONFIG_FILE)
    except OSError:
        return None

    return (info.st_mtime_ns, info.st_size)


def probe_folder(folder):
    """
    Read the folder like a client would. On macOS this is what makes the
    system ask for permission, in the name of this service.
    """

    try:
        with os.scandir(folder) as entries:
            next(entries, None)
    except OSError as error:
        return f"not readable: {error}"

    return "readable"


def list_shared_folders(folders):

    if not folders:
        print("[WARNING] No valid shared folders configured.")
        return

    for folder in folders:
        print(f"[MEDIA]   {folder} ({probe_folder(folder)})")


async def watch_shared_folders(interval=FOLDERS_CHECK_INTERVAL):
    """
    Reload the list of shared folders when the configuration changes, without
    restarting the service. The HTTP server reads the folders on every
    request, so only the log and the folder access check are needed here.
    """

    last = config_signature()

    while True:

        await asyncio.sleep(interval)

        try:

            current = config_signature()

            if current == last:
                continue

            last = current

            print("[MEDIA] Shared folders configuration changed.")
            print("[MEDIA] Configured shared folders:")

            folders = await asyncio.to_thread(get_shared_folders)

            await asyncio.to_thread(list_shared_folders, folders)

        except asyncio.CancelledError:
            raise

        except Exception as error:
            print(f"[ERROR] Could not reload the shared folders: {error}")


async def main(stop_event=None):

    print("=" * 50)
    print(f"          {SERVER_NAME} {SERVER_VERSION}")
    print("=" * 50)
    print(f"[INFO] Device ID: {DEVICE_UUID}")

    # 1. Initialize SQLite
    print("[SQLite] Initializing database...")

    try:
        initialize()
    except Exception as error:
        print(f"[ERROR] Database initialization failed: {error}")
        raise RuntimeError("Database initialization failed.") from error

    # 2. Display shared folders
    shared_folders = get_shared_folders()

    print()
    print("[MEDIA] Configured shared folders:")

    await asyncio.to_thread(list_shared_folders, shared_folders)

    # 3. Scan media library
    #
    # A missing or failed scan must not stop the server: on a fresh install
    # there are no shared folders yet, and a shared drive can be offline when
    # the service starts. The server keeps running with the existing library.
    print()
    scan_completed = False

    if not shared_folders:
        print("[SCANNER] Skipped: no valid shared folders configured.")
        print(
            "[INFO] Add folders in Settings, then use "
            "'Scan and update library' from the tray."
        )
    else:
        print("[SCANNER] Scanning media library...")

        try:
            videos, subtitles, errors = await asyncio.to_thread(
                scan_library
            )

            print(f"[SCANNER] Videos processed: {videos}")
            print(f"[SCANNER] Subtitles processed: {subtitles}")
            print(f"[SCANNER] Errors: {errors}")

            scan_completed = True

        except Exception as error:
            print(f"[ERROR] Media scanner failed: {error}")
            print("[WARNING] Continuing with the existing library.")

    runner = None
    ssdp_transport = None
    notify_socket = None
    notify_task = None
    folders_task = None
    mkv_stop = threading.Event()

    # Keeps Windows awake while media is being streamed (see power.py).
    power.start()

    try:

        # 4. Start HTTP server
        runner = await start_http_server()

        # 5. Start SSDP service
        (
            ssdp_transport,
            notify_socket,
            notify_task
        ) = await start_ssdp()

        # 6. Watch the shared folders configuration
        folders_task = asyncio.create_task(watch_shared_folders())

        # 7. Analyse the MKV files in the background (only when the option
        # that hides the image subtitles is on). It does not start a new
        # file while media is being played.
        threading.Thread(
            target=analyse_mkv_files,
            args=(mkv_stop,),
            kwargs={"busy": power.is_streaming},
            name="MkvAnalysis",
            daemon=True
        ).start()

        print()
        print("=" * 50)
        print(f"          {SERVER_NAME} RUNNING")
        print("=" * 50)
        print("[OK] SQLite database")

        if scan_completed:
            print("[OK] Media scanner")
        else:
            print("[WARNING] Media scanner did not run")

        print("[OK] External SRT subtitles")
        print("[OK] Playback bookmarks")
        print("[OK] MKV analysis (background, when enabled in Settings)")
        print(f"[OK] HTTP server: port {get_http_port()}")
        print("[OK] SSDP service: port 1900")
        print("[OK] SSDP NOTIFY announcements")
        print()
        print("[INFO] Waiting for DLNA client connections...")
        print("=" * 50)

        if stop_event is None:
            await asyncio.Event().wait()
        else:
            await stop_event.wait()

    finally:

        print(f"\n[INFO] Shutting down {SERVER_NAME}...")

        power.stop()

        # The analysis of a big file cannot be interrupted: it is a daemon
        # thread, so it does not hold the server back.
        mkv_stop.set()

        for task in (folders_task, notify_task):

            if task is not None:
                task.cancel()

                try:
                    await task
                except asyncio.CancelledError:
                    pass

        if ssdp_transport is not None:
            ssdp_transport.close()

        if notify_socket is not None:
            notify_socket.close()

        if runner is not None:
            await runner.cleanup()

        print("[OK] Server stopped.")


if __name__ == "__main__":

    try:
        asyncio.run(main())

    except KeyboardInterrupt:
        print("\n[INFO] Shutdown requested by user.")

    except OSError as error:
        print(f"\n[ERROR] Network error: {error}")

    except Exception as error:
        print(f"\n[ERROR] Unexpected server error: {error}")
