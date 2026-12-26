# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)

"""
Extracts the text subtitles (mov_text, also called tx3g) of an MP4 file
(.mp4, .m4v, .mov) and converts them to SRT, without ffmpeg.

An MP4 file has an index (the "moov" box) that says, for every track, where
each sample is and when it starts. The subtitle samples are tiny, so only
they are read, not the video: it is fast on a file of any size.

It gives the same results as mkv_subs.py, so the rest of the program can use
either:

  read_text_tracks(path)             the text subtitle tracks of the file
  extract(path, tracks, scale)       the lines of each track

(the tracks are mkv_subs.SubTrack objects, so mkv_subs.select_tracks,
mkv_subs.file_names and mkv_subs.to_srt work with them too).

Try it on a file:

  python -m media.mp4_subs MOVIE.mp4                 list the tracks
  python -m media.mp4_subs MOVIE.mp4 --lang es       show what would be
                                                     extracted
  python -m media.mp4_subs MOVIE.mp4 --all --out FOLDER
                                                     write the .srt files
"""

import os
import struct
import sys
import time

from pathlib import Path

from media import mkv_subs
from media.mkv_subs import SubTrack


TEXT_SAMPLE_ENTRY = b"tx3g"

# Bits of the display flags of a tx3g track that mean "forced subtitles".
FORCED_FLAGS = 0xC0000000

# The index of a file with many tracks can have a few megabytes.
MAX_MOOV_SIZE = 256 * 1024 * 1024

# Bits of the style of a piece of text.
FACE_BOLD = 1
FACE_ITALIC = 2
FACE_UNDERLINE = 4

FACE_TAGS = (
    (FACE_BOLD, "b"),
    (FACE_ITALIC, "i"),
    (FACE_UNDERLINE, "u")
)


# ---------------------------------------------------------
# BOXES
# ---------------------------------------------------------

def box_header(data, position, end):

    """(type, length of the header, size) of the box at a position."""

    if position + 8 > end:
        raise ValueError("Truncated box")

    size, kind = struct.unpack(">I4s", data[position:position + 8])

    header = 8

    if size == 1:

        if position + 16 > end:
            raise ValueError("Truncated box")

        size = struct.unpack(">Q", data[position + 8:position + 16])[0]
        header = 16

    elif size == 0:
        size = end - position

    if size < header or position + size > end:
        raise ValueError("Invalid box")

    return kind, header, size


def boxes(data, start, end):

    """The boxes between two positions: (type, content start, box end)."""

    position = start

    while position + 8 <= end:

        kind, header, size = box_header(data, position, end)

        yield kind, position + header, position + size

        position += size


def child(data, start, end, kind):

    """(content start, box end) of the first box of this type, or None."""

    for found, content, box_end in boxes(data, start, end):

        if found == kind:
            return content, box_end

    return None


def descend(data, start, end, path):

    """Follow a path of box types: [b"mdia", b"minf"...]."""

    for kind in path:

        found = child(data, start, end, kind)

        if found is None:
            return None

        start, end = found

    return start, end


def read_moov(path):

    """The content of the "moov" box (the index) of the file, or None."""

    with open(path, "rb") as source:

        file_size = os.fstat(source.fileno()).st_size

        position = 0

        while position + 8 <= file_size:

            source.seek(position)

            head = source.read(16)

            size, kind = struct.unpack(">I4s", head[:8])

            header = 8

            if size == 1:
                size = struct.unpack(">Q", head[8:16])[0]
                header = 16

            elif size == 0:
                size = file_size - position

            if size < header:
                raise ValueError("Invalid box")

            if kind == b"moov":

                if size > MAX_MOOV_SIZE:
                    raise ValueError("The index is too big")

                source.seek(position + header)

                return source.read(size - header)

            position += size

    return None


# ---------------------------------------------------------
# TRACKS
# ---------------------------------------------------------

# The languages of the old Macintosh codes (QuickTime), which many MP4 files
# still use: the code is the number of the language in this list (0 is
# English, 1 French...). Only the languages that are used in subtitles.
MAC_LANGUAGES = (
    "eng", "fra", "deu", "ita", "nld", "swe", "spa", "dan", "por", "nor",
    "heb", "jpn", "ara", "fin", "ell", "isl", "mlt", "tur", "hrv", "zho",
    "urd", "hin", "tha", "kor", "lit", "pol", "hun", "est", "lav", "sme",
    "fao", "fas", "rus", "zho", "nld", "gle", "sqi", "ron", "ces", "slk",
    "slv", "yid", "srp", "mkd", "bul", "ukr"
)


def parse_language(value):

    """
    The language of a track: three letters packed in 15 bits ("eng"), or an
    old Macintosh code (a small number).
    """

    if value >= 0x400 and value != 0x7FFF:

        return "".join(
            chr(((value >> shift) & 0x1F) + 0x60) for shift in (10, 5, 0)
        )

    if value < len(MAC_LANGUAGES):
        return MAC_LANGUAGES[value]

    return "und"


def parse_track(moov, start, end, movie_timescale):

    """
    A "trak" box: returns a dictionary with its identifier, language, flags,
    timescale, time offset and the table of its samples, or None if it is not
    a text subtitle track.
    """

    stsd = descend(moov, start, end, [b"mdia", b"minf", b"stbl", b"stsd"])

    if stsd is None:
        return None

    entry = stsd[0] + 8

    if moov[entry + 4:entry + 8] != TEXT_SAMPLE_ENTRY:
        return None

    display_flags = struct.unpack(">I", moov[entry + 16:entry + 20])[0]

    tkhd = child(moov, start, end, b"tkhd")
    mdhd = descend(moov, start, end, [b"mdia", b"mdhd"])
    stbl = descend(moov, start, end, [b"mdia", b"minf", b"stbl"])

    if tkhd is None or mdhd is None or stbl is None:
        return None

    version = moov[tkhd[0]]

    track_id = struct.unpack(
        ">I", moov[tkhd[0] + (12 if version == 0 else 20):][:4]
    )[0]

    version = moov[mdhd[0]]

    if version == 0:
        timescale, _ = struct.unpack(">II", moov[mdhd[0] + 12:mdhd[0] + 20])
        language = struct.unpack(">H", moov[mdhd[0] + 20:mdhd[0] + 22])[0]
    else:
        timescale = struct.unpack(">I", moov[mdhd[0] + 20:mdhd[0] + 24])[0]
        language = struct.unpack(">H", moov[mdhd[0] + 32:mdhd[0] + 34])[0]

    return {
        "id": track_id,
        "language": parse_language(language),
        "forced": bool(display_flags & FORCED_FLAGS),
        "timescale": timescale or 1000,
        "offset": edit_offset(moov, start, end, movie_timescale, timescale),
        "samples": sample_table(moov, stbl[0], stbl[1])
    }


def edit_offset(moov, start, end, movie_timescale, timescale):

    """
    Seconds to add to the time of a sample: the empty edits at the start of
    the track delay it and the start of the first edit moves it back.
    """

    elst = descend(moov, start, end, [b"edts", b"elst"])

    if elst is None or not timescale:
        return 0.0

    version = moov[elst[0]]

    count = struct.unpack(">I", moov[elst[0] + 4:elst[0] + 8])[0]

    position = elst[0] + 8

    delay = 0.0

    for _ in range(count):

        if version == 0:
            duration, media_time = struct.unpack(
                ">Ii", moov[position:position + 8]
            )
            position += 12
        else:
            duration, media_time = struct.unpack(
                ">Qq", moov[position:position + 16]
            )
            position += 20

        if media_time == -1:
            delay += duration / movie_timescale
            continue

        return delay - media_time / timescale

    return delay


def sample_table(moov, start, end):

    """The samples of a track: a list of (offset, size, start, duration)."""

    def table(kind):

        found = child(moov, start, end, kind)

        return found[0] if found else None

    stts = table(b"stts")
    stsc = table(b"stsc")
    stsz = table(b"stsz")
    stco = table(b"stco")
    co64 = table(b"co64")

    if None in (stts, stsc, stsz) or (stco is None and co64 is None):
        return []

    uniform, count = struct.unpack(">II", moov[stsz + 4:stsz + 12])

    if uniform:
        sizes = [uniform] * count

    else:
        sizes = list(struct.unpack(
            f">{count}I", moov[stsz + 12:stsz + 12 + 4 * count]
        ))

    # Where the chunks are.
    if stco is not None:

        chunks = struct.unpack(">I", moov[stco + 4:stco + 8])[0]

        offsets = struct.unpack(
            f">{chunks}I", moov[stco + 8:stco + 8 + 4 * chunks]
        )

    else:

        chunks = struct.unpack(">I", moov[co64 + 4:co64 + 8])[0]

        offsets = struct.unpack(
            f">{chunks}Q", moov[co64 + 8:co64 + 8 + 8 * chunks]
        )

    # How many samples each chunk has.
    runs = struct.unpack(">I", moov[stsc + 4:stsc + 8])[0]

    runs = [
        struct.unpack(">III", moov[stsc + 8 + 12 * index:stsc + 20 + 12 * index])
        for index in range(runs)
    ]

    positions = []

    index = 0
    run = 0

    for chunk_number, chunk_offset in enumerate(offsets, 1):

        while run + 1 < len(runs) and runs[run + 1][0] <= chunk_number:
            run += 1

        offset = chunk_offset

        for _ in range(runs[run][1] if runs else 0):

            if index >= count:
                break

            positions.append((offset, sizes[index]))

            offset += sizes[index]
            index += 1

    # When each sample starts and how long it lasts.
    entries = struct.unpack(">I", moov[stts + 4:stts + 8])[0]

    durations = []

    for entry in range(entries):

        number, delta = struct.unpack(
            ">II", moov[stts + 8 + 8 * entry:stts + 16 + 8 * entry]
        )

        durations.extend([delta] * number)

    samples = []

    moment = 0

    for index, (offset, size) in enumerate(positions):

        duration = durations[index] if index < len(durations) else 0

        samples.append((offset, size, moment, duration))

        moment += duration

    return samples


def read_tracks(path):

    """All the text subtitle tracks, with their samples."""

    moov = read_moov(path)

    if moov is None:
        return []

    movie_timescale = 1000

    mvhd = child(moov, 0, len(moov), b"mvhd")

    if mvhd is not None:

        version = moov[mvhd[0]]

        movie_timescale = struct.unpack(
            ">I", moov[mvhd[0] + (12 if version == 0 else 20):][:4]
        )[0] or 1000

    tracks = []

    for kind, start, end in boxes(moov, 0, len(moov)):

        if kind != b"trak":
            continue

        track = parse_track(moov, start, end, movie_timescale)

        if track is not None:
            tracks.append(track)

    return tracks


def read_text_tracks(path):

    """
    Returns (tracks, None) like mkv_subs.read_text_tracks, or None if the
    file cannot be read.
    """

    try:
        found = read_tracks(path)

    except (OSError, ValueError, struct.error):
        return None

    return [
        SubTrack(
            number=track["id"],
            codec="mov_text",
            language=track["language"],
            forced=track["forced"]
        )
        for track in found
    ], None


# ---------------------------------------------------------
# TEXT
# ---------------------------------------------------------

def sample_text(sample):

    """
    The text of a sample, with the styles that SRT has (b, i, u). A sample
    has the length of the text in two bytes, the text, and then boxes: "styl"
    says which part of the text is bold, italic or underlined.
    """

    if len(sample) < 2:
        return ""

    length = struct.unpack(">H", sample[:2])[0]

    raw = sample[2:2 + length]

    if raw[:2] in (b"\xfe\xff", b"\xff\xfe"):
        text = raw.decode("utf-16", errors="replace")
    else:
        text = raw.decode("utf-8", errors="replace")

    text = text.replace("\r\n", "\n").replace("\r", "\n")

    faces = [0] * len(text)

    try:

        for kind, start, end in boxes(sample, 2 + length, len(sample)):

            if kind != b"styl":
                continue

            count = struct.unpack(">H", sample[start:start + 2])[0]

            for index in range(count):

                position = start + 2 + 12 * index

                first, last, _, face = struct.unpack(
                    ">HHHB", sample[position:position + 7]
                )

                for place in range(first, min(last, len(text))):
                    faces[place] |= face

    except (ValueError, struct.error):
        pass

    result = []
    current = 0

    def change(new):

        nonlocal current

        for flag, tag in reversed(FACE_TAGS):
            if current & flag:
                result.append(f"</{tag}>")

        for flag, tag in FACE_TAGS:
            if new & flag:
                result.append(f"<{tag}>")

        current = new

    for place, character in enumerate(text):

        if character == "\n":
            change(0)
            result.append(character)
            continue

        face = faces[place] & 7

        if face != current:
            change(face)

        result.append(character)

    change(0)

    return "\n".join(line.strip() for line in "".join(result).split("\n")).strip()


def extract(path, tracks, scale=None):

    """
    The lines of the tracks: returns ({track number: [(start, end, text)]},
    "index") with the times in milliseconds.
    """

    wanted = {track.number for track in tracks}

    found = {
        track["id"]: track for track in read_tracks(path)
        if track["id"] in wanted
    }

    work = []

    for number, track in found.items():

        for offset, size, start, duration in track["samples"]:

            # An empty sample is a gap between two lines.
            if size > 2:
                work.append((offset, size, start, duration, number))

    work.sort()

    lines = {number: [] for number in wanted}

    with open(path, "rb") as source:

        for offset, size, start, duration, number in work:

            track = found[number]

            source.seek(offset)

            text = sample_text(source.read(size))

            if not text:
                continue

            begin = start / track["timescale"] + track["offset"]
            finish = begin + duration / track["timescale"]

            lines[number].append((
                int(round(begin * 1000)),
                int(round(max(finish, begin + 0.001) * 1000)),
                text
            ))

    for entries in lines.values():
        entries.sort(key=lambda line: line[0])

    return lines, "index"


# ---------------------------------------------------------
# COMMAND LINE
# ---------------------------------------------------------

def main(argv):

    arguments = []
    favorite = None
    everything = False
    prefer_sdh = False
    output = None

    rest = iter(argv[1:])

    for argument in rest:

        if argument == "--all":
            everything = True

        elif argument == "--lang":
            favorite = next(rest, "")

        elif argument == "--sdh":
            prefer_sdh = True

        elif argument == "--out":
            output = next(rest, "")

        else:
            arguments.append(argument)

    if len(arguments) != 1:
        print("Usage: python -m media.mp4_subs MOVIE.mp4 "
              "[--all | --lang CODE [--sdh]] [--out FOLDER]")
        return 2

    path = arguments[0]

    found = read_text_tracks(path)

    if found is None:
        print("Error: the tracks of the file could not be read.")
        return 1

    tracks, scale = found

    if not tracks:
        print("The file has no text subtitle tracks.")
        return 0

    names = mkv_subs.file_names(path, tracks)

    chosen = []

    if everything:
        chosen = mkv_subs.select_tracks(tracks)
    elif favorite:
        chosen = mkv_subs.select_tracks(tracks, favorite, prefer_sdh)

    numbers = {track.number for track in chosen}

    for track in tracks:

        note = f"   -> {names[track.number]}" if track.number in numbers else ""

        print(f"  {track.describe()}{note}")

    if not chosen:
        return 0

    started = time.monotonic()

    lines, method = extract(path, chosen, scale)

    print(f"Read from the file in {time.monotonic() - started:.1f} s.")

    for track in chosen:

        print(f"  {names[track.number]}: {len(lines[track.number])} line(s)")

        if output:

            Path(output).mkdir(parents=True, exist_ok=True)

            with open(
                Path(output) / names[track.number], "w",
                encoding="utf-8", newline=""
            ) as target:
                target.write(mkv_subs.to_srt(lines[track.number]))

    if output:
        print(f"Written in: {output}")

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
