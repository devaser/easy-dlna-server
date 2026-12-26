# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)


import sys
import traceback

from app_settings import get_hide_image_subtitles
from database.db import initialize
from media.mkv_patches import update_library
from media.sub_extract import update_library as extract_library
from media.scanner import scan_library
from scan_lock import ScanLock, SCAN_BUSY_EXIT_CODE


def analyse_mkv_files():
    """
    When the option that hides the image subtitles is on, find the bytes to
    change in the MKV files that have not been analysed yet (see
    media/mkv_patches.py). A failure here does not make the scan fail.
    """

    if not get_hide_image_subtitles():
        return

    print(
        "[SCANNER] Analysing the image subtitles of the MKV files...",
        flush=True
    )

    try:

        files, changes = update_library()

        print(
            f"[SCANNER] MKV analysis finished: {files} file(s) analysed, "
            f"{changes} change(s).",
            flush=True
        )

    except Exception as error:

        print(
            f"[SCANNER] The MKV analysis failed: {error}",
            flush=True
        )


def extract_subtitles():
    """
    Extract the subtitles of the videos to .srt files, or remove them, as the
    options of Settings say (see media/sub_extract.py). A failure here does
    not make the scan fail.
    """

    try:

        videos, files = extract_library()

        if files:
            print(
                f"[SCANNER] Subtitle extraction finished: {files} file(s).",
                flush=True
            )

    except Exception as error:

        print(
            f"[SCANNER] The subtitle extraction failed: {error}",
            flush=True
        )


def main():
    """Initialize the database and update the media library."""

    # Only one scan at a time (the tray and Settings can both start one).
    lock = ScanLock()

    if not lock.acquire():

        print(
            "[SCANNER] Another library scan is already running.",
            flush=True
        )

        return SCAN_BUSY_EXIT_CODE

    try:

        print(
            "[SCANNER] Initializing database...",
            flush=True
        )

        initialize()

        print(
            "[SCANNER] Starting library update...",
            flush=True
        )

        videos, subtitles, errors = scan_library()

        # This exact format is also read by the tray application.
        print(
            f"Scan completed: {videos} videos, "
            f"{subtitles} subtitles, "
            f"{errors} errors",
            flush=True
        )

        analyse_mkv_files()

        extract_subtitles()

        return 0

    finally:

        lock.release()


if __name__ == "__main__":

    try:

        sys.exit(main())

    except Exception:

        print(
            "[SCANNER] Fatal error:",
            flush=True
        )

        traceback.print_exc()
        sys.exit(1)
