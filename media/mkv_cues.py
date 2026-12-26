# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)

"""
Finds the blocks of some tracks of a Matroska file by reading its Cues index
instead of walking through the whole file.

Many files list every block of their subtitle tracks in the Cues, each with
the position of the cluster and the position of the block inside it. Reading
the index and the headers of the clusters takes a moment, even on a file of
80 GB, while walking through all the blocks takes minutes.

An index can be incomplete, so the result is checked before it is used: a
sample of clusters is walked block by block and must give exactly the same
blocks as the index. If anything does not match, the function returns None
and the caller must walk through the whole file (mkv_hide.block_patches).

  block_patches_from_cues(path, numbers)   the same result as
                                           mkv_hide.block_patches, or None

Try it on a file (it lists the entries of the index for each track):

  python -m media.mkv_cues MOVIE.mkv
  python -m media.mkv_cues MOVIE.mkv --compare    also walks through the
                                                  file and compares
"""

import os
import sys
import time

from collections import Counter

from media import mkv_hide


ID_SEEK_HEAD = 0x114D9B74
ID_SEEK = 0x4DBB
ID_SEEK_ID = 0x53AB
ID_SEEK_POSITION = 0x53AC
ID_CUES = 0x1C53BB6B
ID_CUE_POINT = 0xBB
ID_CUE_TRACK_POSITIONS = 0xB7
ID_CUE_TRACK = 0xF7
ID_CUE_CLUSTER_POSITION = 0xF1
ID_CUE_RELATIVE_POSITION = 0xF0
ID_TIMESTAMP = 0xE7

# Bytes read at the start of a cluster: its header and its first elements.
CLUSTER_PEEK = 128

# Clusters that are walked block by block to check the index.
SAMPLE_CLUSTERS = 16

MAX_CUES_SIZE = 256 * 1024 * 1024


def number(data, position, size):

    return int.from_bytes(data[position:position + size], "big")


def find_cues(source, file_size):

    """
    Returns (segment data start, position, header, size, how) of the Cues of
    the file, or None.
    """

    read_header = mkv_hide.read_header

    identifier, header, size, unknown = read_header(source, 0)

    position = header + size

    identifier, header, size, unknown = read_header(source, position)

    if identifier != mkv_hide.ID_SEGMENT:
        return None

    data_start = position + header

    segment_end = file_size if unknown else min(file_size, data_start + size)

    position = data_start

    # The elements before the first cluster, and the index of the file.
    while position < segment_end:

        identifier, header, size, unknown = read_header(source, position)

        if identifier == ID_CUES:
            return data_start, position, header, size, "before the clusters"

        if identifier == ID_SEEK_HEAD and not unknown:

            source.seek(position + header)
            data = source.read(size)

            for seek_id, seek_position, seek_header, seek_size in (
                mkv_hide.elements(data, 0, len(data))
            ):

                if seek_id != ID_SEEK:
                    continue

                values = {}

                start = seek_position + seek_header

                for item, item_position, item_header, item_size in (
                    mkv_hide.elements(data, start, start + seek_size)
                ):
                    values[item] = number(
                        data,
                        item_position + item_header,
                        item_size
                    )

                if values.get(ID_SEEK_ID) == ID_CUES:

                    target = data_start + values.get(ID_SEEK_POSITION, 0)

                    found, found_header, found_size, _ = read_header(
                        source,
                        target
                    )

                    if found == ID_CUES:
                        return (
                            data_start,
                            target,
                            found_header,
                            found_size,
                            "SeekHead"
                        )

        if identifier == mkv_hide.ID_CLUSTER or unknown:
            break

        position += header + size

    # Without a usable SeekHead: walk through the top level elements.
    while position < segment_end:

        identifier, header, size, unknown = read_header(source, position)

        if unknown:
            return None

        if identifier == ID_CUES:
            return data_start, position, header, size, "walking the file"

        position += header + size

    return None


def read_cues(path):

    """
    Returns (segment data start, how, entries), where each entry is
    (track, cluster position, relative position or None), or None if the
    file has no Cues.
    """

    with open(path, "rb") as source:

        file_size = os.fstat(source.fileno()).st_size

        try:
            found = find_cues(source, file_size)

        except ValueError:
            return None

        if found is None:
            return None

        data_start, position, header, size, how = found

        if size > MAX_CUES_SIZE:
            return None

        source.seek(position + header)
        data = source.read(size)

    entries = []

    for identifier, point, point_header, point_size in (
        mkv_hide.elements(data, 0, len(data))
    ):

        if identifier != ID_CUE_POINT:
            continue

        start = point + point_header

        for inner, place, place_header, place_size in (
            mkv_hide.elements(data, start, start + point_size)
        ):

            if inner != ID_CUE_TRACK_POSITIONS:
                continue

            begin = place + place_header

            track = cluster = relative = None

            for field, field_position, field_header, field_size in (
                mkv_hide.elements(data, begin, begin + place_size)
            ):

                value_position = field_position + field_header

                if field == ID_CUE_TRACK:
                    track = number(data, value_position, field_size)

                elif field == ID_CUE_CLUSTER_POSITION:
                    cluster = number(data, value_position, field_size)

                elif field == ID_CUE_RELATIVE_POSITION:
                    relative = number(data, value_position, field_size)

            if track is not None:
                entries.append((track, cluster, relative))

    return data_start, how, entries


# ---------------------------------------------------------
# BLOCKS FROM THE INDEX
# ---------------------------------------------------------

def cluster_info(source, position):

    """
    (header length, size, timestamp or None) of the cluster at a position, or
    None if there is no cluster there. The timestamp is read from the first
    elements of the cluster, in the same read as the header.
    """

    source.seek(position)
    data = source.read(CLUSTER_PEEK)

    identifier, id_length, _ = mkv_hide.read_vint(data, 0, True)
    size, size_length, unknown = mkv_hide.read_vint(data, id_length, False)

    if identifier != mkv_hide.ID_CLUSTER or unknown:
        return None

    header = id_length + size_length

    timestamp = None
    offset = header

    try:

        while offset < len(data):

            child, child_id_length, _ = mkv_hide.read_vint(
                data, offset, True
            )

            if child in (mkv_hide.ID_SIMPLE_BLOCK, mkv_hide.ID_BLOCK_GROUP):
                break

            child_size, child_size_length, child_unknown = mkv_hide.read_vint(
                data, offset + child_id_length, False
            )

            if child_unknown:
                break

            value = offset + child_id_length + child_size_length

            if child == ID_TIMESTAMP:

                if value + child_size <= len(data):
                    timestamp = number(data, value, child_size)

                break

            offset = value + child_size

    except ValueError:
        pass

    return header, size, timestamp


def cluster_header(source, position):

    """(header length, size) of the cluster at a position, or None."""

    info = cluster_info(source, position)

    return None if info is None else info[:2]


def sample_positions(positions, count):

    positions = sorted(positions)

    if len(positions) <= count:
        return positions

    last = len(positions) - 1

    return sorted({
        positions[index * last // (count - 1)]
        for index in range(count)
    })


def verified(source, file_size, data_start, positions, offsets, numbers):

    """
    Walks through a sample of clusters and checks that they have the same
    blocks of the tracks as the index.
    """

    for position in sample_positions(positions, SAMPLE_CLUSTERS):

        header = cluster_header(source, data_start + position)

        if header is None:
            return False

        start = data_start + position + header[0]
        end = min(start + header[1], file_size)

        real = []

        mkv_hide.scan_cluster(source, start, end, numbers, real)

        real = {offset for offset, _ in real}

        indexed = {offset for offset in offsets if start <= offset < end}

        if real != indexed:
            return False

    return True


def block_patches_from_cues(path, numbers, cues=None, timings=None):

    """
    The (offset, new byte) pairs that turn the blocks of the tracks with
    these numbers into Void elements (the same as mkv_hide.block_patches), or
    None if the index cannot be used. "cues" is for tests. If "timings" is a
    dictionary, it receives the time of each phase (and the number of
    clusters whose header was read).
    """

    if not numbers:
        return []

    located = locate_blocks(path, numbers, cues, timings)

    if located is None:
        return None

    return [(offset, mkv_hide.ID_VOID) for offset, _ in located[0]]


def locate_blocks(path, numbers, cues=None, timings=None):

    """
    Where the blocks of the tracks with these numbers are, from the Cues
    index, checked against a sample of clusters. Returns (blocks, clusters),
    or None if the index cannot be used.

      blocks    sorted list of (offset of the block, position of its cluster)
      clusters  position of a cluster -> (header length, size, timestamp)
    """

    if not numbers:
        return [], {}

    try:

        found = cues if cues is not None else read_cues(path)

        if found is None:
            return None

        data_start, _, entries = found

        wanted = [entry for entry in entries if entry[0] in numbers]

        if not wanted:
            return None

        if any(cluster is None or relative is None
               for _, cluster, relative in wanted):
            return None

        positions = {cluster for _, cluster, _ in entries if cluster is not None}

        with open(path, "rb") as source:

            file_size = os.fstat(source.fileno()).st_size

            headers = {}

            phase = time.monotonic()

            for position in sorted({cluster for _, cluster, _ in wanted}):

                info = cluster_info(source, data_start + position)

                if info is None:
                    return None

                headers[position] = info

            if timings is not None:
                timings["cluster headers"] = time.monotonic() - phase
                timings["clusters read"] = len(headers)

            offsets = {}

            for _, cluster, relative in wanted:

                header_length, size, _ = headers[cluster]

                if relative >= size:
                    return None

                offsets[
                    data_start + cluster + header_length + relative
                ] = data_start + cluster

            phase = time.monotonic()

            checked = verified(
                source,
                file_size,
                data_start,
                positions,
                offsets,
                numbers
            )

            if timings is not None:
                timings["check of a sample"] = time.monotonic() - phase

            if not checked:
                return None

    except (OSError, ValueError):
        return None

    blocks = sorted(offsets.items())

    clusters = {
        data_start + position: info for position, info in headers.items()
    }

    return blocks, clusters


# ---------------------------------------------------------
# COMMAND LINE
# ---------------------------------------------------------

def main(argv):

    arguments = []
    codec_ids = set()
    compare = False

    rest = iter(argv[1:])

    for argument in rest:

        if argument == "--compare":
            compare = True

        elif argument == "--codec":
            # For tests: use the tracks of this codec instead of the images.
            codec_ids.add(next(rest, ""))

        else:
            arguments.append(argument)

    if len(arguments) != 1:
        print("Usage: python -m media.mkv_cues MOVIE.mkv [--compare]")
        return 2

    path = arguments[0]

    tracks = mkv_hide.read_tracks(path)

    if not tracks:
        print("Error: the tracks of the file could not be read.")
        return 1

    started = time.monotonic()

    found = read_cues(path)

    read_time = time.monotonic() - started

    if found is None:
        print("The file has no Cues index.")
        return 0

    _, how, entries = found

    counts = Counter(track for track, _, _ in entries)

    print(f"Cues found ({how}). Entries per track:")

    for track in tracks:

        note = "   <- image subtitle" if track.is_image_subtitle else ""

        print(f"  {track.describe()}: {counts[track.number]}{note}")

    numbers = mkv_hide.hidden_track_numbers(
        tracks,
        codec_ids or mkv_hide.IMAGE_SUBTITLE_CODEC_IDS
    )

    started = time.monotonic()

    timings = {}

    fast = block_patches_from_cues(path, numbers, cues=found, timings=timings)

    fast_time = time.monotonic() - started

    print(f"Reading the index: {read_time:.1f} s.")

    for name, value in timings.items():

        if name == "clusters read":
            print(f"  clusters whose header was read: {value}")
        else:
            print(f"  {name}: {value:.1f} s")

    if fast is None:
        print("The index cannot be used for this file (the file would be "
              "walked through).")

    else:
        print(f"From the index: {len(fast)} block(s) in {fast_time:.1f} s.")

    if not compare:
        return 0

    started = time.monotonic()

    slow = mkv_hide.block_patches(path, numbers)

    print(
        f"Walking through the file: {len(slow)} block(s) in "
        f"{time.monotonic() - started:.1f} s."
    )

    if fast is not None:
        print("Same result:", sorted(slow) == fast)

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
