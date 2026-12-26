# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)

"""
Hide the image subtitle tracks (PGS, VobSub, DVB) of a Matroska (.mkv) file
without touching the file and without ffmpeg.

A TV learns which tracks a .mkv file has by reading the header of the file,
not from the DLNA description of the server. So the tracks cannot be hidden
in the description, but they can be hidden in the header, as it is sent to
the TV: the "track type" of each image subtitle track is changed from
"subtitle" (17) to "control" (32), a type that players do not show. That is
one byte per track. The file keeps its size, so seeking works as always, and
the rest of the file is sent as it is.

A TV may lose data of the video if the file still has blocks of a track that
it does not know. So the blocks of the hidden tracks can be turned into Void
elements too (--blocks). It is the same trick: the identifier of the block is
one byte, and the size of the file does not change. This needs a walk through
the clusters of the file, reading only the headers of the blocks.

A second method (--void) turns the whole track entry into a "Void" element,
which readers skip, so the track is not declared at all. It is also one byte
per track: the identifier of the entry.

This module finds those bytes. It reads only the header of the file (the
tracks are at the beginning), so it is fast on a file of any size.

  patches_for_file(path)   the list of (offset, new byte) for a file
  apply_patches(chunk, start, patches)
                           patch a chunk of the file that begins at "start"
                           (what the server does when it sends the file)

It can be tried on its own, without the server:

  python -m media.mkv_hide MOVIE.mkv                 list the tracks
  python -m media.mkv_hide MOVIE.mkv COPY.mkv        write a copy with the
                                                     image subtitles hidden
  python -m media.mkv_hide --void MOVIE.mkv COPY.mkv  the same, with the
                                                     second method
  python -m media.mkv_hide --void --blocks MOVIE.mkv COPY.mkv
                                                     also void the blocks
"""

import argparse
import os
import sys

from bisect import bisect_left

from dataclasses import dataclass
from pathlib import Path


# Element identifiers of Matroska (EBML).
ID_SEGMENT = 0x18538067
ID_CLUSTER = 0x1F43B675
ID_TRACKS = 0x1654AE6B
ID_TRACK_ENTRY = 0xAE
ID_TRACK_NUMBER = 0xD7
ID_TRACK_TYPE = 0x83
ID_CODEC_ID = 0x86
ID_LANGUAGE = 0x22B59C
ID_NAME = 0x536E
ID_CRC32 = 0xBF
ID_VOID = 0xEC
ID_SIMPLE_BLOCK = 0xA3
ID_BLOCK_GROUP = 0xA0
ID_BLOCK = 0xA1

TRACK_TYPE_SUBTITLE = 17

# "Control" tracks are meant for the player itself and are never shown.
TRACK_TYPE_HIDDEN = 32

# The codec identifiers of the image subtitles.
IMAGE_SUBTITLE_CODEC_IDS = {
    "S_HDMV/PGS",
    "S_VOBSUB",
    "S_DVBSUB"
}

TRACK_TYPE_NAMES = {
    1: "video",
    2: "audio",
    3: "complex",
    16: "logo",
    17: "subtitle",
    18: "buttons",
    32: "control",
    33: "metadata"
}

# The header is small, but a damaged file must not make us read forever.
MAX_TRACKS_SIZE = 16 * 1024 * 1024

COPY_BLOCK_SIZE = 8 * 1024 * 1024


@dataclass
class Track:

    number: int = 0
    kind: int = 0
    codec: str = ""
    language: str = ""
    name: str = ""

    # Where the byte with the track type is, in the file.
    type_offset: int = -1
    type_size: int = 0

    # Where the track entry begins, and the checksum of the track list (if
    # the file has one). Both identifiers are one byte long.
    entry_offset: int = -1
    crc_offset: int = -1

    @property
    def is_image_subtitle(self):

        return (
            self.kind == TRACK_TYPE_SUBTITLE
            and self.codec in IMAGE_SUBTITLE_CODEC_IDS
        )

    def describe(self):

        text = (
            f"#{self.number} "
            f"{TRACK_TYPE_NAMES.get(self.kind, 'type ' + str(self.kind))} "
            f"{self.codec}"
        )

        if self.language:
            text += f" ({self.language})"

        if self.name:
            text += f' "{self.name}"'

        return text


# ---------------------------------------------------------
# EBML
# ---------------------------------------------------------

def read_vint(data, position, keep_marker):

    """
    Reads a variable length integer. Returns (value, length, unknown_size).
    Identifiers keep their length marker, sizes do not.
    """

    if position >= len(data):
        raise ValueError("Unexpected end of data")

    first = data[position]

    length = 1
    mask = 0x80

    while length <= 8 and not (first & mask):
        mask >>= 1
        length += 1

    if length > 8 or position + length > len(data):
        raise ValueError("Invalid EBML number")

    value = first if keep_marker else first & (mask - 1)

    for byte in data[position + 1:position + length]:
        value = (value << 8) | byte

    unknown = (not keep_marker) and value == (1 << (7 * length)) - 1

    return value, length, unknown


def read_header(source, position):

    """
    The element that starts at a position of the file: returns
    (identifier, header length, size, unknown_size).
    """

    source.seek(position)

    data = source.read(16)

    identifier, id_length, _ = read_vint(data, 0, True)
    size, size_length, unknown = read_vint(data, id_length, False)

    return identifier, id_length + size_length, size, unknown


def elements(data, start, end):

    """The elements found in data between two positions."""

    position = start

    while position < end:

        identifier, id_length, _ = read_vint(data, position, True)
        size, size_length, unknown = read_vint(
            data,
            position + id_length,
            False
        )

        header = id_length + size_length

        if unknown:
            size = end - position - header

        yield identifier, position, header, size

        position += header + size


def parse_track_entry(data, start, end, base):

    """
    A track. base is where data begins in the file, so that the offsets are
    those of the file.
    """

    track = Track()

    for identifier, position, header, size in elements(data, start, end):

        value_start = position + header

        value = data[value_start:value_start + size]

        if identifier == ID_TRACK_NUMBER:
            track.number = int.from_bytes(value, "big")

        elif identifier == ID_TRACK_TYPE:
            track.kind = int.from_bytes(value, "big")
            track.type_offset = base + value_start + size - 1
            track.type_size = size

        elif identifier == ID_CODEC_ID:
            track.codec = value.decode("ascii", errors="replace")

        elif identifier == ID_LANGUAGE:
            track.language = value.decode("ascii", errors="replace")

        elif identifier == ID_NAME:
            track.name = value.decode("utf-8", errors="replace")

    return track


def read_tracks(path):

    """
    The tracks of a Matroska file, in the order of the file. Returns an empty
    list if the file is not Matroska or its tracks cannot be found in the
    header.
    """

    try:

        with open(path, "rb") as source:

            file_size = os.fstat(source.fileno()).st_size

            # The EBML header, then the Segment.
            identifier, header, size, unknown = read_header(source, 0)

            position = header + size

            identifier, header, size, unknown = read_header(source, position)

            if identifier != ID_SEGMENT:
                return []

            position += header

            segment_end = (
                file_size if unknown else min(file_size, position + size)
            )

            while position < segment_end:

                identifier, header, size, unknown = read_header(
                    source,
                    position
                )

                if identifier == ID_CLUSTER or unknown:
                    return []

                if identifier == ID_TRACKS:

                    if size > MAX_TRACKS_SIZE:
                        return []

                    source.seek(position + header)
                    data = source.read(size)

                    base = position + header

                    tracks = []
                    crc_offset = -1

                    for (
                        entry_id, entry_position, entry_header, entry_size
                    ) in elements(data, 0, len(data)):

                        if entry_id == ID_CRC32:
                            crc_offset = base + entry_position

                        elif entry_id == ID_TRACK_ENTRY:
                            start = entry_position + entry_header
                            track = parse_track_entry(
                                data,
                                start,
                                start + entry_size,
                                base
                            )
                            track.entry_offset = base + entry_position
                            tracks.append(track)

                    for track in tracks:
                        track.crc_offset = crc_offset

                    return tracks

                position += header + size

    except (OSError, ValueError):
        return []

    return []


# ---------------------------------------------------------
# BLOCKS
# ---------------------------------------------------------

def block_track_number(data, position):

    """The track number at the start of the content of a block."""

    number, _, _ = read_vint(data, position, False)

    return number


def scan_cluster(source, start, end, numbers, patches):

    position = start

    while position < end:

        source.seek(position)
        data = source.read(32)

        identifier, id_length, _ = read_vint(data, 0, True)
        size, size_length, unknown = read_vint(data, id_length, False)

        if unknown:
            raise ValueError("Element of unknown size inside a cluster")

        header = id_length + size_length

        if identifier == ID_SIMPLE_BLOCK:

            if block_track_number(data, header) in numbers:
                patches.append((position, ID_VOID))

        elif identifier == ID_BLOCK_GROUP:

            inner = position + header
            inner_end = inner + size

            while inner < inner_end:

                source.seek(inner)
                inner_data = source.read(32)

                inner_id, inner_id_length, _ = read_vint(inner_data, 0, True)
                inner_size, inner_size_length, inner_unknown = read_vint(
                    inner_data,
                    inner_id_length,
                    False
                )

                if inner_unknown:
                    raise ValueError("Element of unknown size in a group")

                inner_header = inner_id_length + inner_size_length

                if inner_id == ID_BLOCK:

                    if block_track_number(inner_data, inner_header) in numbers:
                        patches.append((position, ID_VOID))

                    break

                inner += inner_header + inner_size

        position += header + size


def block_patches(path, numbers):

    """
    The (offset, new byte) pairs that turn into Void elements all the blocks
    of the tracks with these numbers. Raises ValueError if the file cannot be
    walked (for example, clusters of unknown size).
    """

    patches = []

    if not numbers:
        return patches

    with open(path, "rb") as source:

        file_size = os.fstat(source.fileno()).st_size

        identifier, header, size, unknown = read_header(source, 0)

        position = header + size

        identifier, header, size, unknown = read_header(source, position)

        if identifier != ID_SEGMENT:
            raise ValueError("Not a Matroska file")

        position += header

        segment_end = file_size if unknown else min(file_size, position + size)

        while position < segment_end:

            identifier, header, size, unknown = read_header(source, position)

            if unknown:
                raise ValueError("Element of unknown size in the segment")

            if identifier == ID_CLUSTER:
                scan_cluster(
                    source,
                    position + header,
                    min(position + header + size, file_size),
                    numbers,
                    patches
                )

            position += header + size

    return patches


# ---------------------------------------------------------
# PATCHES
# ---------------------------------------------------------

def hidden_track_numbers(tracks, codec_ids=IMAGE_SUBTITLE_CODEC_IDS):

    return {
        track.number for track in tracks
        if track.kind == TRACK_TYPE_SUBTITLE and track.codec in codec_ids
    }


def patches_for_tracks(
    tracks,
    codec_ids=IMAGE_SUBTITLE_CODEC_IDS,
    void=False
):

    """
    The (offset, new byte) pairs that hide the subtitle tracks with those
    codecs. With void=True the track entries are turned into Void elements.
    """

    patches = []

    for track in tracks:

        if track.kind != TRACK_TYPE_SUBTITLE or track.codec not in codec_ids:
            continue

        if void:
            patches.append((track.entry_offset, ID_VOID))
            continue

        # The track type is one byte in every real file.
        if track.type_offset < 0 or track.type_size != 1:
            continue

        patches.append((track.type_offset, TRACK_TYPE_HIDDEN))

    # The checksum of the track list no longer matches: void it too.
    if patches and tracks[0].crc_offset >= 0:
        patches.append((tracks[0].crc_offset, ID_VOID))

    return patches


def patches_for_file(
    path,
    codec_ids=IMAGE_SUBTITLE_CODEC_IDS,
    void=False,
    blocks=False
):

    tracks = read_tracks(path)

    patches = patches_for_tracks(tracks, codec_ids, void)

    if blocks and patches:

        patches += block_patches(path, hidden_track_numbers(tracks, codec_ids))

    return sorted(patches)


def apply_patches(chunk, start, patches):

    """
    Returns the chunk of the file that begins at offset "start", with the
    patches that fall inside it applied. The patches must be sorted by
    offset (patches_for_file returns them so).
    """

    end = start + len(chunk)

    result = None

    index = bisect_left(patches, (start,))

    while index < len(patches) and patches[index][0] < end:

        offset, value = patches[index]

        if result is None:
            result = bytearray(chunk)

        result[offset - start] = value

        index += 1

    return bytes(result) if result is not None else chunk


# ---------------------------------------------------------
# COMMAND LINE
# ---------------------------------------------------------

def copy_with_patches(source_path, destination_path, patches):

    temporary = Path(str(destination_path) + ".part")

    try:

        with open(source_path, "rb") as source, open(temporary, "wb") as target:

            offset = 0

            while True:

                chunk = source.read(COPY_BLOCK_SIZE)

                if not chunk:
                    break

                target.write(apply_patches(chunk, offset, patches))

                offset += len(chunk)

        os.replace(temporary, destination_path)

    finally:

        try:
            temporary.unlink()
        except OSError:
            pass


def main(argv=None):

    parser = argparse.ArgumentParser(
        prog="python -m media.mkv_hide",
        description=(
            "Hide the image subtitle tracks (PGS, VobSub, DVB) of a .mkv "
            "file."
        )
    )

    parser.add_argument("source", help="the .mkv file")
    parser.add_argument(
        "destination",
        nargs="?",
        help="the copy to write (without it, only the tracks are listed)"
    )
    parser.add_argument(
        "--codec",
        action="append",
        help=(
            "hide the subtitle tracks of this Matroska codec identifier "
            "instead of the image subtitles (for tests); can be repeated"
        )
    )

    parser.add_argument(
        "--void",
        action="store_true",
        help="remove the track entries instead of changing their type"
    )

    parser.add_argument(
        "--blocks",
        action="store_true",
        help="also turn the blocks of the hidden tracks into Void elements"
    )

    args = parser.parse_args(argv)

    tracks = read_tracks(args.source)

    if not tracks:
        print("Error: the tracks of the file could not be read.")
        return 1

    codec_ids = set(args.codec) if args.codec else IMAGE_SUBTITLE_CODEC_IDS

    patches = patches_for_tracks(tracks, codec_ids, args.void)
    header_patches = len(patches)

    changed = {offset for offset, _ in patches}
    hidden = 0

    for track in tracks:

        note = ""

        offset = track.entry_offset if args.void else track.type_offset

        if offset in changed:
            note = "   <- hidden"
            hidden += 1

        print(f"  {track.describe()}{note}")

    if not patches:
        print("No track to hide.")
        return 0

    print(f"{hidden} track(s) to hide, {header_patches} byte(s) to change.")

    if args.blocks:

        print("Looking for the blocks of those tracks...")

        try:
            patches += block_patches(
                args.source,
                hidden_track_numbers(tracks, codec_ids)
            )
        except (OSError, ValueError) as error:
            print(f"Error: the blocks could not be found: {error}")
            return 1

        patches.sort()

        print(f"{len(patches) - header_patches} block(s) to void.")

    if not args.destination:
        return 0

    if Path(args.destination).resolve() == Path(args.source).resolve():
        print("Error: the copy must be a different file.")
        return 1

    try:
        copy_with_patches(args.source, args.destination, patches)

    except OSError as error:
        print(f"Error: {error}")
        return 1

    print(f"Written: {args.destination}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
