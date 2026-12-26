# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)

"""
Changes the language code of some subtitle tracks of a Matroska (.mkv) file as
it is sent to a TV, without touching the file and without changing its size.

A Samsung TV reads the language of a track from the "Language" element of the
header (three letters, ISO 639-2) and does not know some of those codes: with
"cze", "swe" or "tur" it shows "Language 1", but with the two letter codes
"cs", "sv" and "tr" it shows Czech, Swedish and Turkish. The code has to get
one letter shorter and the size of the file must not change, so there are two
ways, and a test on a TV tells which one it accepts:

  size   the size of the element is written with two bytes (0x40 0x02), which
         the format allows, and the code takes the two bytes that follow
  nul    the code is "cs" followed by a zero byte, as in a C string

Both are patches of a few bytes, like those of mkv_hide.py (apply_patches).

  python -m media.mkv_lang MOVIE.mkv                    list the tracks
  python -m media.mkv_lang MOVIE.mkv COPY.mkv --size 3,4 --nul 5
                                                        write a copy (for
                                                        trying it on a TV)
"""

import os
import sys

from media import mkv_hide


ID_LANGUAGE = mkv_hide.ID_LANGUAGE

# A Samsung TV knows a few three letter codes in full ("eng", "spa", "fre",
# "ger", "chi") and, for the others, looks at the first two letters ("sve"
# shows Swedish, "csx" Czech). So "cze" (cz), "swe" (sw) and "tur" (tu) are
# not understood, and "rum" (ru) would show Russian. These codes are changed
# to the two letter code of the language, which the TV does know (tested on a
# Samsung TV for cs, sv and tr, and for pt, ja, pl, nl, el, ro, bg and sk in a
# list of two letter codes).
SAMSUNG_FIXES = {
    "cze": "cs",
    "ces": "cs",
    "swe": "sv",
    "tur": "tr",
    "por": "pt",
    "jpn": "ja",
    "pol": "pl",
    "dut": "nl",
    "gre": "el",
    "rum": "ro",
    "bul": "bg",
    "slo": "sk",
    "slk": "sk"
}


def language_elements(path):

    """
    The "Language" element of each track: {track number: (offset of the
    element, header length, size, value)}. Empty if they cannot be read.
    """

    found = {}

    try:

        with open(path, "rb") as source:

            file_size = os.fstat(source.fileno()).st_size

            identifier, header, size, unknown = mkv_hide.read_header(source, 0)

            position = header + size

            identifier, header, size, unknown = mkv_hide.read_header(
                source, position
            )

            if identifier != mkv_hide.ID_SEGMENT:
                return {}

            position += header

            segment_end = (
                file_size if unknown else min(file_size, position + size)
            )

            while position < segment_end:

                identifier, header, size, unknown = mkv_hide.read_header(
                    source, position
                )

                if identifier == mkv_hide.ID_CLUSTER or unknown:
                    return {}

                if identifier == mkv_hide.ID_TRACKS:

                    if size > mkv_hide.MAX_TRACKS_SIZE:
                        return {}

                    base = position + header

                    source.seek(base)
                    data = source.read(size)

                    for entry, entry_position, entry_header, entry_size in (
                        mkv_hide.elements(data, 0, len(data))
                    ):

                        if entry != mkv_hide.ID_TRACK_ENTRY:
                            continue

                        number = 0
                        language = None

                        start = entry_position + entry_header

                        for item, item_position, item_header, item_size in (
                            mkv_hide.elements(data, start, start + entry_size)
                        ):

                            value_start = item_position + item_header

                            value = data[value_start:value_start + item_size]

                            if item == mkv_hide.ID_TRACK_NUMBER:
                                number = int.from_bytes(value, "big")

                            elif item == ID_LANGUAGE:
                                language = (
                                    base + item_position,
                                    item_header,
                                    item_size,
                                    value.decode("ascii", errors="replace")
                                )

                        if language is not None:
                            found[number] = language

                    return found

                position += header + size

    except (OSError, ValueError):
        return {}

    return found


def language_patches(path, methods, fixes=SAMSUNG_FIXES):

    """
    The (offset, new byte) pairs that change the language of the tracks.
    methods: {track number: "size" or "nul"}, or just "size" or "nul" for all
    the tracks. Only codes in "fixes" that are written in the usual way
    (three letters, size in one byte) change.
    """

    patches = []

    for number, (offset, header, size, value) in (
        language_elements(path).items()
    ):

        method = methods if isinstance(methods, str) else methods.get(number)

        new = fixes.get(value)

        if method is None or new is None:
            continue

        # The identifier takes three bytes, the size one, the code three.
        if header != 4 or size != 3 or len(new) != 2:
            continue

        letters = new.encode("ascii")

        if method == "size":

            patches += [
                (offset + 3, 0x40),
                (offset + 4, 0x02),
                (offset + 5, letters[0]),
                (offset + 6, letters[1])
            ]

        elif method == "nul":

            patches += [
                (offset + 4, letters[0]),
                (offset + 5, letters[1]),
                (offset + 6, 0x00)
            ]

    return sorted(patches)


def samsung_patches(path):

    """
    The patches that give a Samsung TV language codes that it knows, for all
    the tracks of the file (audio and subtitles).
    """

    return language_patches(path, "size")


def parse_numbers(text):

    return {int(part) for part in text.split(",") if part.strip()}


def main(argv):

    arguments = []
    methods = {}

    rest = iter(argv[1:])

    for argument in rest:

        if argument in ("--size", "--nul"):

            for number in parse_numbers(next(rest, "")):
                methods[number] = argument[2:]

        else:
            arguments.append(argument)

    if not 1 <= len(arguments) <= 2:
        print("Usage: python -m media.mkv_lang MOVIE.mkv [COPY.mkv "
              "[--size TRACKS] [--nul TRACKS]]")
        return 2

    source = arguments[0]

    elements = language_elements(source)

    if not elements:
        print("Error: the languages of the file could not be read.")
        return 1

    tracks = {track.number: track for track in mkv_hide.read_tracks(source)}

    for number, (_, _, _, value) in sorted(elements.items()):

        track = tracks.get(number)

        kind = ""

        if track is not None:
            kind = mkv_hide.TRACK_TYPE_NAMES.get(track.kind, "")

        note = ""

        if value in SAMSUNG_FIXES:
            note = f"   <- can be changed to {SAMSUNG_FIXES[value]}"

        if number in methods:
            note += f" ({methods[number]})"

        print(f"  #{number} {kind} {value}{note}")

    if len(arguments) == 1:
        return 0

    patches = language_patches(source, methods)

    if not patches:
        print("Nothing to change.")
        return 0

    destination = arguments[1]

    if os.path.abspath(destination) == os.path.abspath(source):
        print("Error: the copy must be a different file.")
        return 1

    mkv_hide.copy_with_patches(source, destination, patches)

    print(f"{len(patches)} byte(s) changed. Written: {destination}")

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
