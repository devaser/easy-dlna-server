# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)

"""
Extracts the text subtitles of the videos of the library to .srt files, so
that the TVs can use them as external subtitles (see mkv_subs.py).

What is extracted depends on the options of Settings (app_settings.py):

  favorite   only one subtitle: the one in the favorite language (or the
             first track when there is none in that language)
  all        every text subtitle of the video

The main subtitle (the favorite one) is saved without the code of the
language in its name, "Movie.srt", because a Samsung TV reads only one
external subtitle and does not show the language of its file name. The others
are saved as "Movie.en.srt", "Movie.fr.srt"... for the TVs that list them all
(LG...). The language of every file is also kept in the database, so that it
is announced even for the main one (see server/upnp.py).

The files go to <data folder>/subtitles/<id of the video>/ or, as an option,
next to the video. A video that already has an .srt of its own is left alone.
Everything that was extracted is removed when the options change, when the
video changes and when the video disappears from the library.

The slow part (reading the video) is done before the database is touched, and
the changes to the database and the files are then made in one short
transaction: the scanner and the other threads also write to the database, and
a long transaction would make them fail with "database is locked".

  update_library(stop, busy)   extract what is missing (the files are made
                               once per video and per set of options)
  forget_media(conn, id)       remove what was extracted for a video

Try it without the server (it needs a library already scanned):

  python -m media.sub_extract
"""

import json
import os
import shutil
import sqlite3
import sys
import time

from pathlib import Path

from app_settings import (
    get_clean_subtitle_codes,
    get_extract_fallback,
    get_extract_location,
    get_extract_mode,
    get_extract_only_non_mkv,
    get_extract_subtitles,
    get_favorite_language,
    get_favorite_sdh
)
from database.db import connect, initialize
from media import mkv_subs, mp4_subs
from media.mkv_patches import wait_until_idle
from platform_paths import get_data_dir


SUBTITLES_FOLDER = "subtitles"

# Videos from which subtitles can be extracted: Matroska and MP4 (and the
# QuickTime files that are built the same way).
MP4_EXTENSIONS = {".mp4", ".m4v", ".mov"}

EXTENSIONS = {".mkv"} | MP4_EXTENSIONS

# Raise it when the way of extracting changes, so that everything is done
# again.
VERSION = 1


def subtitles_folder():

    return get_data_dir() / SUBTITLES_FOLDER


def ensure_schema(conn):

    """
    Adds what the extraction needs to the database: the "source" of each
    subtitle ("folder" for the .srt files found next to the videos, which is
    what the scanner keeps up to date, or "extracted") and the record of what
    was extracted for each video.
    """

    columns = {row[1] for row in conn.execute("PRAGMA table_info(subtitles)")}

    if not columns:
        return

    if "source" not in columns:

        conn.execute(
            "ALTER TABLE subtitles "
            "ADD COLUMN source TEXT NOT NULL DEFAULT 'folder'"
        )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS subtitle_extractions (
            media_id INTEGER PRIMARY KEY,
            video_size INTEGER NOT NULL,
            video_mtime_ns INTEGER NOT NULL,
            settings_key TEXT NOT NULL,

            FOREIGN KEY (media_id)
                REFERENCES media(id)
                ON DELETE CASCADE
        )
        """
    )

    conn.commit()


def current_options():

    return {
        "version": VERSION,
        "enabled": get_extract_subtitles(),
        "mode": get_extract_mode(),
        "language": get_favorite_language(),
        "sdh": get_favorite_sdh(),
        "only_non_mkv": get_extract_only_non_mkv(),
        "location": get_extract_location(),
        "fallback": get_extract_fallback(),
        "clean": get_clean_subtitle_codes()
    }


# ---------------------------------------------------------
# REMOVE
# ---------------------------------------------------------

def forget_media(conn, media_id):

    """
    Removes the files that were extracted for a video, their entries in the
    database and the record of the extraction.
    """

    rows = conn.execute(
        """
        SELECT subtitle_path
        FROM subtitles
        WHERE media_id = ? AND source = 'extracted'
        """,
        (media_id,)
    ).fetchall()

    for (path,) in rows:

        try:
            Path(path).unlink()

        except FileNotFoundError:
            pass

        except OSError as error:
            print(f"[SUBS] Could not remove {path}: {error}", flush=True)

    conn.execute(
        "DELETE FROM subtitles WHERE media_id = ? AND source = 'extracted'",
        (media_id,)
    )

    conn.execute(
        "DELETE FROM subtitle_extractions WHERE media_id = ?",
        (media_id,)
    )

    # The folder of the video in the data folder is ours: whatever is left in
    # it (for example after an interrupted extraction) goes too.
    shutil.rmtree(subtitles_folder() / str(media_id), ignore_errors=True)


def remove_orphan_folders(conn):

    """Folders of videos that are no longer in the library."""

    folder = subtitles_folder()

    if not folder.is_dir():
        return

    known = {
        str(row[0]) for row in conn.execute("SELECT id FROM media")
    }

    for entry in folder.iterdir():

        if entry.is_dir() and entry.name not in known:
            shutil.rmtree(entry, ignore_errors=True)


# ---------------------------------------------------------
# EXTRACT
# ---------------------------------------------------------

def backend_for(video):

    """The module that reads the subtitles of this kind of file."""

    if Path(video).suffix.casefold() in MP4_EXTENSIONS:
        return mp4_subs

    return mkv_subs


def pick_main(tracks, language, prefer_sdh, fallback="first"):

    """
    The preferred track: in the preferred language. If there is none, the
    first track of the video, or None when the option says "none".
    """

    if not language:
        return tracks[0]

    if not any(mkv_subs.same_language(track, language) for track in tracks):
        return tracks[0] if fallback == "first" else None

    return mkv_subs.select_tracks(tracks, language, prefer_sdh)[0]


def clean_lines(lines):

    """Removes the codes that a TV does not understand from every line."""

    cleaned = {}

    for number, entries in lines.items():

        cleaned[number] = [
            (start, end, text)
            for start, end, text in (
                (start, end, mkv_subs.clean_codes(text))
                for start, end, text in entries
            )
            if text
        ]

    return cleaned


def target_path(video, media_id, name, location):

    if location == "movie":
        return video.parent / name

    return subtitles_folder() / str(media_id) / name


def write_srt(path, lines):

    path.parent.mkdir(parents=True, exist_ok=True)

    temporary = Path(str(path) + ".part")

    with open(temporary, "w", encoding="utf-8", newline="") as target:
        target.write(mkv_subs.to_srt(lines))

    os.replace(temporary, path)


def prepare_media(video, options):

    """
    Read the subtitles of one video (the slow part, no database involved).
    Returns ([(track, file name, lines)], method).
    """

    backend = backend_for(video)

    found = backend.read_text_tracks(video)

    if found is None:
        return [], ""

    tracks, scale = found

    if not tracks:
        return [], ""

    main = pick_main(
        tracks,
        options["language"],
        options["sdh"],
        options["fallback"]
    )

    if options["mode"] == "all":

        chosen = (
            tracks if main is None
            else [main] + [track for track in tracks if track is not main]
        )

    else:
        chosen = [] if main is None else [main]

    if not chosen:
        return [], ""

    others = [track for track in chosen if track is not main]

    names = mkv_subs.file_names(video, others)

    if main is not None:
        names[main.number] = f"{video.stem}.srt"

    lines, method = backend.extract(video, chosen, scale)

    if options["clean"]:
        lines = clean_lines(lines)

    prepared = [
        (track, names[track.number], lines[track.number])
        for track in chosen
        if lines[track.number]
    ]

    return prepared, method


def store_media(conn, media_id, video, prepared, options):

    """Write the files and their entries in the database. Returns the count."""

    written = 0

    for track, name, lines in prepared:

        path = target_path(video, media_id, name, options["location"])

        # Next to the video, a file that is not ours is never replaced (in the
        # data folder everything is ours).
        if options["location"] != "data" and path.exists():
            print(f"[SUBS] {path.name} already exists: left as it is.", flush=True)
            continue

        try:
            write_srt(path, lines)

        except OSError as error:

            # For example a folder that the program may not write to (macOS
            # asks for permission, and a system service may not have it). It
            # is said once: it is tried again when the video or the options
            # change.
            print(f"[SUBS] Could not write {path}: {error}", flush=True)
            continue

        conn.execute(
            """
            INSERT INTO subtitles
            (media_id, subtitle_path, language, format, source)
            VALUES (?, ?, ?, 'srt', 'extracted')
            ON CONFLICT(media_id, subtitle_path) DO UPDATE SET
                language = excluded.language,
                source = 'extracted'
            """,
            (media_id, str(path), track.base_code)
        )

        written += 1

    return written


def process_media(conn, media_id, video_path, options):

    """
    Bring the subtitles of one video in line with the options. Returns the
    number of files written (0 if nothing was done or needed).
    """

    video = Path(video_path)

    info = os.stat(video)

    has_own = conn.execute(
        """
        SELECT COUNT(*)
        FROM subtitles
        WHERE media_id = ? AND source = 'folder'
        """,
        (media_id,)
    ).fetchone()[0] > 0

    key = json.dumps(dict(options, has_own=has_own), sort_keys=True)

    state = conn.execute(
        """
        SELECT video_size, video_mtime_ns, settings_key
        FROM subtitle_extractions
        WHERE media_id = ?
        """,
        (media_id,)
    ).fetchone()

    if state == (info.st_size, info.st_mtime_ns, key):
        return 0

    skip = (
        has_own
        or (options["only_non_mkv"] and video.suffix.casefold() == ".mkv")
    )

    started = time.monotonic()

    prepared = []
    method = ""

    # The slow part comes first and does not touch the database.
    if not skip:

        try:
            prepared, method = prepare_media(video, options)

        except (OSError, ValueError) as error:

            # It is not tried again until the video or the options change.
            print(f"[SUBS] {video.name}: not extracted ({error})", flush=True)

    # Then one short transaction. If the database is busy this fails before
    # anything is changed, and it is tried again later.
    conn.execute("BEGIN IMMEDIATE")

    try:

        # Another process (the scanner and the server can run at the same
        # time) may have done this video while it was being read.
        if conn.execute(
            """
            SELECT video_size, video_mtime_ns, settings_key
            FROM subtitle_extractions
            WHERE media_id = ?
            """,
            (media_id,)
        ).fetchone() == (info.st_size, info.st_mtime_ns, key):

            conn.rollback()

            return 0

        # What was extracted before is removed.
        forget_media(conn, media_id)

        written = store_media(conn, media_id, video, prepared, options)

        conn.execute(
            """
            INSERT OR REPLACE INTO subtitle_extractions
            (media_id, video_size, video_mtime_ns, settings_key)
            VALUES (?, ?, ?, ?)
            """,
            (media_id, info.st_size, info.st_mtime_ns, key)
        )

        conn.commit()

    except BaseException:

        conn.rollback()
        raise

    if written:
        print(
            f"[SUBS] {video.name}: {written} subtitle file(s) "
            f"({method}, {time.monotonic() - started:.1f} s)",
            flush=True
        )

    return written


def update_library(stop=None, busy=None):

    """
    Extracts the subtitles of the videos that need it. Stops early if the
    "stop" event is set; "busy" is a function: while it returns true no new
    video is started. Returns (videos done, files written).
    """

    options = current_options()

    conn = connect()

    done = 0
    total = 0

    try:

        ensure_schema(conn)

        if not options["enabled"]:

            # Everything that was extracted is removed.
            rows = conn.execute(
                """
                SELECT media_id FROM subtitles WHERE source = 'extracted'
                UNION
                SELECT media_id FROM subtitle_extractions
                """
            ).fetchall()

            for (media_id,) in rows:
                forget_media(conn, media_id)

            conn.commit()

            remove_orphan_folders(conn)

            return 0, 0

        remove_orphan_folders(conn)

        rows = conn.execute("SELECT id, file_path FROM media").fetchall()

        for media_id, path in rows:

            if stop is not None and stop.is_set():
                break

            if Path(path).suffix.casefold() not in EXTENSIONS:
                continue

            if busy is not None and not wait_until_idle(stop, busy):
                break

            try:
                written = process_media(conn, media_id, path, options)

            except OSError as error:

                # For example a drive that is offline: it is tried again.
                print(f"[SUBS] {Path(path).name}: {error}", flush=True)
                continue

            except sqlite3.OperationalError as error:

                # Another program is writing (the scanner, for example).
                print(
                    f"[SUBS] The database is busy ({error}): "
                    "it will be tried again later.",
                    flush=True
                )
                break

            done += 1
            total += written

    finally:
        conn.close()

    return done, total


def main():

    initialize()

    started = time.monotonic()

    done, total = update_library()

    print(
        f"Videos checked: {done}, subtitle files written: {total}, "
        f"{time.monotonic() - started:.1f} s."
    )

    return 0


if __name__ == "__main__":
    sys.exit(main())
