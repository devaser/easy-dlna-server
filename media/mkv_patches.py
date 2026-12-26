# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)

"""
Remembers, for every .mkv file of the library, which bytes must change to
hide its image subtitles (PGS, VobSub, DVB) from the TV (see mkv_hide.py).

Finding them is fast when the Cues index of the file lists the blocks of the
subtitle tracks (see mkv_cues.py). Otherwise it means walking through the
whole file, reading the headers of all its blocks, which takes minutes on a
big movie. So it is done in the background, once per file, and the result is
kept in the database:

  update_library(stop)   compute the patches of the files that need it
  run_forever(stop)      the same, again and again (a thread of the server)
  get_patches(id, path)  the patches to apply while a file is sent, or None
                         when they are not known (yet) or are out of date

Every patch turns one byte into the Void identifier, so only the offsets are
stored. A patch is used only if the file still has the size and the date it
had when it was walked; otherwise the file is sent as it is.

Try it without the server (it needs a library already scanned):

  python -m media.mkv_patches
"""

import os
import sys
import threading
import time

from array import array
from collections import OrderedDict
from pathlib import Path

from app_settings import get_fix_language_codes, get_hide_image_subtitles
from database.db import connect, initialize
from media import mkv_cues, mkv_hide, mkv_lang


EXTENSIONS = {".mkv"}

# Codecs whose tracks are hidden (a variable, so that tests can change it).
CODEC_IDS = mkv_hide.IMAGE_SUBTITLE_CODEC_IDS

VOID = mkv_hide.ID_VOID

# Seconds between two looks for new or changed files.
CHECK_INTERVAL = 60

# Lists of patches kept in memory (a TV asks for many ranges of one file).
CACHE_SIZE = 8

# Seconds between two checks while the analysis is paused.
PAUSE_CHECK_SECONDS = 5

_table_ready = False
_cache = OrderedDict()
_cache_lock = threading.Lock()


def ensure_table(conn):

    global _table_ready

    if _table_ready:
        return

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS mkv_patches (
            media_id INTEGER PRIMARY KEY,
            file_size INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            offsets BLOB NOT NULL,

            FOREIGN KEY (media_id)
                REFERENCES media(id)
                ON DELETE CASCADE
        )
        """
    )

    conn.commit()

    _table_ready = True


def pack_offsets(offsets):

    values = array("Q", offsets)

    if sys.byteorder == "big":
        values.byteswap()

    return values.tobytes()


def unpack_offsets(data):

    values = array("Q")
    values.frombytes(bytes(data))

    if sys.byteorder == "big":
        values.byteswap()

    return list(values)


def file_signature(path):

    info = os.stat(path)

    return info.st_size, info.st_mtime_ns


def is_mkv(path):

    return Path(path).suffix.casefold() in EXTENSIONS


# ---------------------------------------------------------
# COMPUTE
# ---------------------------------------------------------

def compute_patches(path):

    """
    The patches of a file and how they were found: "index" (from the Cues),
    "walk" (walking through the file) or "" (nothing to hide).
    """

    tracks = mkv_hide.read_tracks(path)

    patches = mkv_hide.patches_for_tracks(tracks, CODEC_IDS, void=True)

    if not patches:
        return [], ""

    numbers = mkv_hide.hidden_track_numbers(tracks, CODEC_IDS)

    blocks = mkv_cues.block_patches_from_cues(path, numbers)

    method = "index"

    if blocks is None:
        blocks = mkv_hide.block_patches(path, numbers)
        method = "walk"

    return sorted(patches + blocks), method


def update_file(conn, media_id, path):

    """
    Find the patches of one file and store them. Returns (number of patches,
    method); 0 patches when the file has nothing to hide.
    """

    signature = file_signature(path)

    try:
        patches, method = compute_patches(path)

    except ValueError as error:

        # A file that cannot be walked is sent as it is.
        print(f"[MKV] {Path(path).name}: not changed ({error})", flush=True)
        patches, method = [], ""

    offsets = sorted(offset for offset, _ in patches)

    with conn:

        conn.execute(
            """
            INSERT OR REPLACE INTO mkv_patches
            (media_id, file_size, mtime_ns, offsets)
            VALUES (?, ?, ?, ?)
            """,
            (
                media_id,
                signature[0],
                signature[1],
                pack_offsets(offsets)
            )
        )

    return len(offsets), method


def files_to_update(conn):

    """The (id, path) of the .mkv files without up-to-date patches."""

    rows = conn.execute(
        """
        SELECT m.id, m.file_path, p.file_size, p.mtime_ns
        FROM media m
        LEFT JOIN mkv_patches p ON p.media_id = m.id
        """
    ).fetchall()

    result = []

    for media_id, path, stored_size, stored_mtime in rows:

        if not is_mkv(path):
            continue

        try:
            signature = file_signature(path)

        except OSError:
            continue

        if (stored_size, stored_mtime) != signature:
            result.append((media_id, path))

    return result


def wait_until_idle(stop, busy):

    """
    Waits while busy() is true (a movie is being played, so the disk is
    needed for it). Returns False if "stop" was set meanwhile.
    """

    announced = False

    while busy():

        if not announced:
            print("[MKV] Paused while media is being played.", flush=True)
            announced = True

        if stop is not None and stop.wait(PAUSE_CHECK_SECONDS):
            return False

        if stop is None:
            time.sleep(PAUSE_CHECK_SECONDS)

    return stop is None or not stop.is_set()


def update_library(stop=None, busy=None):

    """
    Finds the patches of the files that need it. Stops early if the
    "stop" event (a threading.Event) is set. busy is an optional function:
    while it returns true no new file is started. Returns (files, patches).
    """

    conn = connect()

    files = 0
    total = 0

    try:

        ensure_table(conn)

        for media_id, path in files_to_update(conn):

            if stop is not None and stop.is_set():
                break

            if busy is not None and not wait_until_idle(stop, busy):
                break

            started = time.monotonic()

            try:
                count, method = update_file(conn, media_id, path)

            except OSError as error:

                # For example a drive that is offline: it is tried again.
                print(f"[MKV] {Path(path).name}: {error}", flush=True)
                continue

            files += 1
            total += count

            if count:
                print(
                    f"[MKV] {Path(path).name}: {count} change(s) "
                    f"({method}, {time.monotonic() - started:.1f} s)",
                    flush=True
                )

    finally:
        conn.close()

    return files, total


def run_forever(stop, interval=CHECK_INTERVAL, busy=None):

    """
    Body of the background thread: look for work until "stop" is set. While
    the option that hides the subtitles is off, it does nothing. While busy()
    is true (see update_library) it does not start new files.
    """

    while not stop.is_set():

        try:

            if get_hide_image_subtitles():
                update_library(stop, busy)

            # Imported here because sub_extract uses this module too.
            from media import sub_extract

            sub_extract.update_library(stop, busy)

        except Exception as error:
            print(f"[MKV] Background update failed: {error}", flush=True)

        stop.wait(interval)


# ---------------------------------------------------------
# USE
# ---------------------------------------------------------

def get_patches(media_id, path):

    """
    The patches for the file, as a sorted list of (offset, byte) for
    mkv_hide.apply_patches. They hide the image subtitles (when that option
    is on and the file has been analysed) and fix the language codes for a
    Samsung TV (when that option is on). An empty list means "nothing to
    change"; None means "not known yet, out of date or both options off: send
    the file as it is".
    """

    if not is_mkv(path):
        return None

    hide = get_hide_image_subtitles()
    fix = get_fix_language_codes()

    if not hide and not fix:
        return None

    try:
        signature = file_signature(path)

    except OSError:
        return None

    key = (media_id, hide, fix)

    with _cache_lock:

        cached = _cache.get(key)

        if cached is not None and cached[0] == signature:
            _cache.move_to_end(key)
            return cached[1]

    patches = []

    # False while the analysis of the image subtitles is still to be done:
    # the answer is then not kept in memory.
    complete = True

    if hide:

        conn = connect()

        try:

            ensure_table(conn)

            row = conn.execute(
                """
                SELECT file_size, mtime_ns, offsets
                FROM mkv_patches
                WHERE media_id = ?
                """,
                (media_id,)
            ).fetchone()

        finally:
            conn.close()

        if row is not None and (row[0], row[1]) == signature:
            patches += [(offset, VOID) for offset in unpack_offsets(row[2])]

        else:
            complete = False

    if fix:
        patches += mkv_lang.samsung_patches(path)

    patches = sorted(set(patches))

    if not patches and not complete:
        return None

    if complete:

        with _cache_lock:

            _cache[key] = (signature, patches)
            _cache.move_to_end(key)

            while len(_cache) > CACHE_SIZE:
                _cache.popitem(last=False)

    return patches


def main():

    initialize()

    started = time.monotonic()

    files, total = update_library()

    print(
        f"Files walked: {files}, changes found: {total}, "
        f"{time.monotonic() - started:.1f} s."
    )

    return 0


if __name__ == "__main__":
    sys.exit(main())
