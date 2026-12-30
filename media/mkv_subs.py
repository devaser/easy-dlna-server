# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)

"""
Extracts the text subtitles (SRT and ASS/SSA) of a Matroska (.mkv) file and
converts them to SRT, without ffmpeg.

The blocks of the subtitle tracks are found with the Cues index of the file
(see mkv_cues.py), so only those blocks are read, not the whole file. If the
index cannot be used, the file is walked through (slow on a big file).

  read_text_tracks(path)             the text subtitle tracks of the file
  select_tracks(tracks, ...)         which ones to extract
  file_names(video_path, tracks)     the SRT file name of each track
  extract(path, tracks, scale)       the lines of each track
  to_srt(lines)                      the text of the .srt file

Try it on a file:

  python -m media.mkv_subs MOVIE.mkv                 list the tracks
  python -m media.mkv_subs MOVIE.mkv --lang es       show what would be
                                                     extracted (favorite
                                                     language; add --sdh to
                                                     prefer the SDH version)
  python -m media.mkv_subs MOVIE.mkv --all --out FOLDER
                                                     write the .srt files
"""

import os
import re
import sys
import time
import zlib

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from media import mkv_cues, mkv_hide


ID_INFO = 0x1549A966
ID_TIMESTAMP_SCALE = 0x2AD7B1
ID_LANGUAGE_IETF = 0x22B59D
ID_FLAG_DEFAULT = 0x88
ID_FLAG_FORCED = 0x55AA
ID_FLAG_HEARING_IMPAIRED = 0x55AB
ID_BLOCK_DURATION = 0x9B
ID_CONTENT_ENCODINGS = 0x6D80
ID_CONTENT_ENCODING = 0x6240
ID_ENCODING_ORDER = 0x5031
ID_ENCODING_SCOPE = 0x5032
ID_ENCODING_TYPE = 0x5033
ID_CONTENT_COMPRESSION = 0x5034
ID_COMPRESSION_ALGO = 0x4254
ID_COMPRESSION_SETTINGS = 0x4255

# The compressions of a track that can be undone.
COMPRESSION_ZLIB = 0
HEADER_STRIPPING = 3

TEXT_CODEC_IDS = {
    "S_TEXT/UTF8",
    "S_TEXT/ASCII",
    "S_TEXT/SSA",
    "S_TEXT/ASS"
}

ASS_CODEC_IDS = {"S_TEXT/SSA", "S_TEXT/ASS"}

MAX_HEADER_SIZE = 16 * 1024 * 1024

# The biggest subtitle block that is read (a real one has a few hundred bytes).
MAX_BLOCK_SIZE = 1024 * 1024

# A line without a known duration stays on the screen this long (ms).
DEFAULT_DURATION = 3000

# Matroska uses the codes of ISO 639-2; players and TVs expect the two letter
# codes of ISO 639-1 in the name of a subtitle file ("Movie.es.srt").
LANGUAGE_CODES = {
    "afr": "af", "alb": "sq", "sqi": "sq", "ara": "ar", "arm": "hy",
    "hye": "hy", "aze": "az", "baq": "eu", "eus": "eu", "bel": "be",
    "ben": "bn", "bos": "bs", "bul": "bg", "bur": "my", "mya": "my",
    "cat": "ca", "chi": "zh", "zho": "zh", "hrv": "hr", "cze": "cs",
    "ces": "cs", "dan": "da", "dut": "nl", "nld": "nl", "eng": "en",
    "est": "et", "fin": "fi", "fre": "fr", "fra": "fr", "glg": "gl",
    "geo": "ka", "kat": "ka", "ger": "de", "deu": "de", "gre": "el",
    "ell": "el", "heb": "he", "hin": "hi", "hun": "hu", "ice": "is",
    "isl": "is", "ind": "id", "gle": "ga", "ita": "it", "jpn": "ja",
    "kor": "ko", "lav": "lv", "lit": "lt", "mac": "mk", "mkd": "mk",
    "may": "ms", "msa": "ms", "mlt": "mt", "nor": "no", "nob": "nb",
    "nno": "nn", "per": "fa", "fas": "fa", "pol": "pl", "por": "pt",
    "rum": "ro", "ron": "ro", "rus": "ru", "srp": "sr", "slo": "sk",
    "slk": "sk", "slv": "sl", "spa": "es", "swe": "sv", "tam": "ta",
    "tel": "te", "tha": "th", "tur": "tr", "ukr": "uk", "urd": "ur",
    "vie": "vi", "wel": "cy", "cym": "cy", "tgl": "tl", "fil": "tl"
}


@dataclass
class SubTrack:

    number: int = 0
    codec: str = ""
    language: str = "und"
    ietf: str = ""
    name: str = ""
    default: bool = False
    forced: bool = False
    hearing_impaired: bool = False

    # How the blocks are stored: (algorithm, settings) in the order in which
    # they must be undone. None if it is something that cannot be read.
    encodings: tuple = ()

    @property
    def is_ass(self):

        return self.codec in ASS_CODEC_IDS

    @property
    def base_code(self):

        """The two letter code of the language: "es", "pt", "und"."""

        primary = (
            self.ietf.strip().split("-")[0].lower() or self.language.lower()
        )

        if len(primary) == 2:
            return primary

        return LANGUAGE_CODES.get(primary, primary or "und")

    @property
    def language_code(self):

        """
        The code with the region or script when the file has one: "es",
        "pt-BR", "es-419", "zh-Hant".
        """

        ietf = self.ietf.strip()

        if "-" in ietf:
            return re.sub(r"[^A-Za-z0-9-]", "", ietf)

        return self.base_code

    @property
    def is_forced(self):

        return self.forced or "forced" in self.name.lower()

    @property
    def is_sdh(self):

        return (
            self.hearing_impaired
            or re.search(r"\bsdh\b|\bhi\b", self.name.lower()) is not None
        )

    def describe(self):

        text = f"#{self.number} {self.codec} ({self.language_code})"

        if self.name:
            text += f' "{self.name}"'

        if self.is_forced:
            text += " [forced]"

        return text


# ---------------------------------------------------------
# TRACKS
# ---------------------------------------------------------

def children(data, start, end):

    """(identifier, value start, value end) of the elements in a range."""

    for identifier, position, header, size in mkv_hide.elements(
        data, start, end
    ):
        yield identifier, position + header, position + header + size


def parse_encodings(data, start, end):

    """
    The compressions of the blocks of a track, in the order in which they
    must be undone, or None if the track is encrypted or uses a compression
    that is not supported.
    """

    found = []

    for identifier, first, last in children(data, start, end):

        if identifier != ID_CONTENT_ENCODING:
            continue

        order = 0
        scope = 1
        kind = 0
        algorithm = COMPRESSION_ZLIB
        settings = b""

        for item, item_start, item_end in children(data, first, last):

            value = data[item_start:item_end]

            if item == ID_ENCODING_ORDER:
                order = int.from_bytes(value, "big")

            elif item == ID_ENCODING_SCOPE:
                scope = int.from_bytes(value, "big")

            elif item == ID_ENCODING_TYPE:
                kind = int.from_bytes(value, "big")

            elif item == ID_CONTENT_COMPRESSION:

                for inner, inner_start, inner_end in children(
                    data, item_start, item_end
                ):

                    if inner == ID_COMPRESSION_ALGO:
                        algorithm = int.from_bytes(
                            data[inner_start:inner_end], "big"
                        )

                    elif inner == ID_COMPRESSION_SETTINGS:
                        settings = bytes(data[inner_start:inner_end])

        # Bit 1 of the scope: the encoding applies to the blocks.
        if not scope & 1:
            continue

        if kind != 0 or algorithm not in (COMPRESSION_ZLIB, HEADER_STRIPPING):
            return None

        found.append((order, algorithm, settings))

    # The one with the highest order was applied last: it is undone first.
    found.sort(key=lambda encoding: encoding[0], reverse=True)

    return tuple((algorithm, settings) for _, algorithm, settings in found)


def decode_block(data, encodings):

    """The original data of a block. Raises ValueError if it is damaged."""

    for algorithm, settings in encodings:

        if algorithm == HEADER_STRIPPING:
            data = settings + data
            continue

        decompressor = zlib.decompressobj()

        try:
            data = decompressor.decompress(data, MAX_BLOCK_SIZE)

        except zlib.error as error:
            raise ValueError(f"Damaged compressed block ({error})") from error

        if not decompressor.eof:
            raise ValueError("Compressed block incomplete or too big")

    return data

def parse_track(data, start, end):

    track = SubTrack()
    kind = 0

    for identifier, position, header, size in mkv_hide.elements(
        data, start, end
    ):

        value_start = position + header
        value = data[value_start:value_start + size]

        if identifier == mkv_hide.ID_TRACK_NUMBER:
            track.number = int.from_bytes(value, "big")

        elif identifier == mkv_hide.ID_TRACK_TYPE:
            kind = int.from_bytes(value, "big")

        elif identifier == mkv_hide.ID_CODEC_ID:
            track.codec = value.decode("ascii", errors="replace")

        elif identifier == mkv_hide.ID_LANGUAGE:
            track.language = value.decode("ascii", errors="replace")

        elif identifier == ID_LANGUAGE_IETF:
            track.ietf = value.decode("ascii", errors="replace")

        elif identifier == mkv_hide.ID_NAME:
            track.name = value.decode("utf-8", errors="replace")

        elif identifier == ID_FLAG_DEFAULT:
            track.default = int.from_bytes(value, "big") != 0

        elif identifier == ID_FLAG_FORCED:
            track.forced = int.from_bytes(value, "big") != 0

        elif identifier == ID_FLAG_HEARING_IMPAIRED:
            track.hearing_impaired = int.from_bytes(value, "big") != 0

        elif identifier == ID_CONTENT_ENCODINGS:
            track.encodings = parse_encodings(
                data, value_start, value_start + size
            )

    return kind, track


def read_text_tracks(path):

    """
    Returns (tracks, timestamp scale) where tracks are the text subtitle
    tracks (SRT, ASS, SSA) in the order of the file, or None if the file is
    not Matroska or its tracks cannot be read.
    """

    scale = 1000000
    tracks = None

    try:

        with open(path, "rb") as source:

            file_size = os.fstat(source.fileno()).st_size

            identifier, header, size, unknown = mkv_hide.read_header(source, 0)

            position = header + size

            identifier, header, size, unknown = mkv_hide.read_header(
                source, position
            )

            if identifier != mkv_hide.ID_SEGMENT:
                return None

            position += header

            segment_end = (
                file_size if unknown else min(file_size, position + size)
            )

            while position < segment_end:

                identifier, header, size, unknown = mkv_hide.read_header(
                    source, position
                )

                if identifier == mkv_hide.ID_CLUSTER or unknown:
                    break

                if identifier in (ID_INFO, mkv_hide.ID_TRACKS):

                    if size > MAX_HEADER_SIZE:
                        return None

                    source.seek(position + header)
                    data = source.read(size)

                    if identifier == ID_INFO:

                        for item, item_position, item_header, item_size in (
                            mkv_hide.elements(data, 0, len(data))
                        ):
                            if item == ID_TIMESTAMP_SCALE:
                                start = item_position + item_header
                                scale = int.from_bytes(
                                    data[start:start + item_size], "big"
                                ) or scale

                    else:

                        tracks = []

                        for item, item_position, item_header, item_size in (
                            mkv_hide.elements(data, 0, len(data))
                        ):

                            if item != mkv_hide.ID_TRACK_ENTRY:
                                continue

                            start = item_position + item_header

                            kind, track = parse_track(
                                data, start, start + item_size
                            )

                            if (
                                kind == mkv_hide.TRACK_TYPE_SUBTITLE
                                and track.codec in TEXT_CODEC_IDS
                                and track.encodings is not None
                            ):
                                tracks.append(track)

                position += header + size

    except (OSError, ValueError):
        return None

    if tracks is None:
        return None

    return tracks, scale


# Codes that mean the same language as another one.
LANGUAGE_ALIASES = {"nb": "no", "nn": "no", "iw": "he", "in": "id"}


def primary_language(code):

    primary = code.strip().lower().split("-")[0]

    return LANGUAGE_ALIASES.get(primary, primary)


def same_language(track, language):

    if not language.strip():
        return False

    return primary_language(track.language_code) == primary_language(language)


def select_tracks(tracks, favorite=None, prefer_sdh=False):

    """
    Which tracks to extract. Without a favorite language: all of them. With
    one: the first track in that language that is not forced and, between
    the standard and the SDH (for the hearing impaired) version, the one
    that was asked for, or the other one if there is only that. If there is
    no track in that language, the first track of the file.
    """

    if not tracks:
        return []

    if not favorite:
        return list(tracks)

    matching = [track for track in tracks if same_language(track, favorite)]

    # A language with a region ("es-ES") prefers the track of that region.
    if "-" in favorite:

        exact = [
            track for track in matching
            if track.language_code.lower() == favorite.strip().lower()
        ]

        matching = exact or matching

    if matching:

        complete = [track for track in matching if not track.is_forced]

        candidates = complete or matching

        wanted = [track for track in candidates if track.is_sdh == prefer_sdh]

        return [(wanted or candidates)[0]]

    return [tracks[0]]


def file_names(video_path, tracks):

    """
    The name of the .srt file of each track, next to the video:
    "Movie.es.srt", "Movie.en.sdh.srt", "Movie.es.forced.srt". TVs know the
    two letter code, so the region ("pt-BR") is kept only when several tracks
    have the same language. Two tracks that would get the same name get a
    number ("Movie.es.2.srt"). Returns {track number: file name}.
    """

    stem = Path(video_path).stem

    languages = Counter(track.base_code for track in tracks)

    names = {}
    used = set()

    for track in tracks:

        code = (
            track.language_code if languages[track.base_code] > 1
            else track.base_code
        )

        parts = [code]

        if track.is_forced:
            parts.append("forced")

        if track.is_sdh:
            parts.append("sdh")

        suffix = ".".join(parts)

        candidate = suffix
        count = 1

        while candidate.lower() in used:
            count += 1
            candidate = f"{suffix}.{count}"

        used.add(candidate.lower())

        names[track.number] = f"{stem}.{candidate}.srt"

    return names


# ---------------------------------------------------------
# BLOCKS
# ---------------------------------------------------------

def walk_blocks(path, numbers):

    """
    Slow way to find the blocks: walk through the clusters. Same result as
    mkv_cues.locate_blocks.
    """

    blocks = []
    clusters = {}

    with open(path, "rb") as source:

        file_size = os.fstat(source.fileno()).st_size

        identifier, header, size, unknown = mkv_hide.read_header(source, 0)

        position = header + size

        identifier, header, size, unknown = mkv_hide.read_header(
            source, position
        )

        position += header

        segment_end = file_size if unknown else min(file_size, position + size)

        while position < segment_end:

            identifier, header, size, unknown = mkv_hide.read_header(
                source, position
            )

            if unknown:
                raise ValueError("Element of unknown size in the segment")

            if identifier == mkv_hide.ID_CLUSTER:

                info = mkv_cues.cluster_info(source, position)

                if info is None:
                    raise ValueError("Cluster that cannot be read")

                found = []

                mkv_hide.scan_cluster(
                    source,
                    position + header,
                    min(position + header + size, file_size),
                    numbers,
                    found
                )

                if found:

                    clusters[position] = info

                    blocks.extend((offset, position) for offset, _ in found)

            position += header + size

    return sorted(blocks), clusters


def read_block(source, offset):

    """
    The block at an offset (a SimpleBlock or a BlockGroup): returns
    (track number, timestamp relative to its cluster, duration or None,
    data). Raises ValueError if it is not a block this tool understands.
    """

    source.seek(offset)

    data = source.read(4096)

    identifier, id_length, _ = mkv_hide.read_vint(data, 0, True)
    size, size_length, unknown = mkv_hide.read_vint(data, id_length, False)

    if unknown or size > MAX_BLOCK_SIZE:
        raise ValueError("Block of an unexpected size")

    header = id_length + size_length

    if header + size > len(data):
        source.seek(offset)
        data = source.read(header + size)

    payload = data[header:header + size]

    duration = None

    if identifier == mkv_hide.ID_BLOCK_GROUP:

        block = None

        for child, position, child_header, child_size in mkv_hide.elements(
            payload, 0, len(payload)
        ):

            start = position + child_header

            if child == mkv_hide.ID_BLOCK:
                block = payload[start:start + child_size]

            elif child == ID_BLOCK_DURATION:
                duration = int.from_bytes(payload[start:start + child_size], "big")

        if block is None:
            raise ValueError("Group without a block")

    elif identifier == mkv_hide.ID_SIMPLE_BLOCK:
        block = payload

    else:
        raise ValueError("Not a block")

    track, track_length, _ = mkv_hide.read_vint(block, 0, False)

    relative = int.from_bytes(block[track_length:track_length + 2], "big", signed=True)

    flags = block[track_length + 2]

    if flags & 0x06:
        raise ValueError("Laced block")

    return track, relative, duration, block[track_length + 3:]


# ---------------------------------------------------------
# CONVERSION
# ---------------------------------------------------------

def ass_text(data):

    """The text of an ASS event, with the styles that SRT has (i, b, u)."""

    fields = data.decode("utf-8", errors="replace").split(",", 8)

    if len(fields) < 9:
        return ""

    text = fields[8]

    # Drawings (vector graphics) are not text.
    if re.search(r"\{[^}]*\\p[1-9]", text):
        return ""

    opened = set()

    def tags(match):

        result = ""

        for letter, state in re.findall(r"\\([ibu])([01])", match.group(1)):

            if state == "1" and letter not in opened:
                opened.add(letter)
                result += f"<{letter}>"

            elif state == "0" and letter in opened:
                opened.discard(letter)
                result += f"</{letter}>"

        return result

    text = re.sub(r"\{([^}]*)\}", tags, text)

    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")

    for letter in sorted(opened):
        text += f"</{letter}>"

    return "\n".join(line.strip() for line in text.split("\n")).strip()


def srt_text(data):

    text = data.decode("utf-8", errors="replace")

    return "\n".join(
        line.rstrip() for line in text.replace("\r\n", "\n").split("\n")
    ).strip()


# Codes of positions and styles of the ASS format, "{\\an8}" or "{\\pos(5,9)}",
# that many .srt files carry inside their text.
OVERRIDE_CODES = re.compile(r"\{[^{}]*\\[^{}]*\}")

# The tags of HTML (and of WebVTT): <font color="...">, <c.yellow>, <v Name>.
HTML_TAGS = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9]*)[^<>]*>")

KEPT_TAGS = {"b", "i", "u"}


def clean_codes(text):

    """
    Removes the codes that a TV does not understand and shows as text:
    the codes of position and style of ASS ("{\\an8}"), the HTML tags other
    than <b>, <i> and <u>, and the line breaks of ASS written as text ("\\N").
    Returns "" if nothing is left.
    """

    text = OVERRIDE_CODES.sub("", text)

    def tag(match):

        if match.group(2).lower() in KEPT_TAGS:
            return f"<{match.group(1)}{match.group(2).lower()}>"

        return ""

    text = HTML_TAGS.sub(tag, text)

    text = (
        text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    )

    text = re.sub(r"(?m)^\\an?[1-9]", "", text)

    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]

    return "\n".join(line for line in lines if line).strip()


def read_lines(path, by_number, scale, blocks, clusters):

    """The raw lines of the tracks, read from the blocks that were located."""

    raw = {number: [] for number in by_number}

    with open(path, "rb") as source:

        for offset, cluster in blocks:

            track, relative, duration, data = read_block(source, offset)

            if track not in by_number:
                raise ValueError("Unexpected track in a block")

            timestamp = clusters[cluster][2]

            if timestamp is None:
                raise ValueError("Cluster without a timestamp")

            start = (timestamp + relative) * scale / 1000000

            end = None if duration is None else start + duration * scale / 1000000

            data = decode_block(data, by_number[track].encodings)

            if by_number[track].is_ass:
                text = ass_text(data)
            else:
                text = srt_text(data)

            if text:
                raw[track].append((start, end, text))

    return raw


def extract(path, tracks, scale):

    """
    The lines of the tracks: returns ({track number: [(start, end, text)]},
    method) with the times in milliseconds and the method used to find the
    blocks ("index" or "walk").
    """

    by_number = {track.number: track for track in tracks}
    numbers = set(by_number)

    method = "index"

    located = mkv_cues.locate_blocks(path, numbers)

    raw = None

    if located is not None:

        try:
            raw = read_lines(path, by_number, scale, *located)

        except (ValueError, IndexError):
            # The index points to something wrong: walk through the file.
            pass

    if raw is None:
        method = "walk"
        raw = read_lines(path, by_number, scale, *walk_blocks(path, numbers))

    result = {}

    for number, lines in raw.items():

        lines.sort(key=lambda line: line[0])

        fixed = []

        for index, (start, end, text) in enumerate(lines):

            if end is None:

                end = start + DEFAULT_DURATION

                if index + 1 < len(lines):
                    end = min(end, lines[index + 1][0])

            fixed.append((int(round(start)), int(round(max(end, start + 1))), text))

        result[number] = fixed

    return result, method


def srt_time(milliseconds):

    milliseconds = max(0, int(milliseconds))

    hours, rest = divmod(milliseconds, 3600000)
    minutes, rest = divmod(rest, 60000)
    seconds, millis = divmod(rest, 1000)

    return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"


def to_srt(lines):

    """The content of the .srt file for a list of (start, end, text)."""

    parts = []

    for index, (start, end, text) in enumerate(lines, 1):

        parts.append(
            f"{index}\r\n{srt_time(start)} --> {srt_time(end)}\r\n"
            + text.replace("\n", "\r\n")
            + "\r\n"
        )

    return "\r\n".join(parts)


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
        print("Usage: python -m media.mkv_subs MOVIE.mkv "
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

    names = file_names(path, tracks)

    chosen = []

    if everything:
        chosen = select_tracks(tracks)
    elif favorite:
        chosen = select_tracks(tracks, favorite, prefer_sdh)

    chosen_numbers = {track.number for track in chosen}

    for track in tracks:

        note = ""

        if track.number in chosen_numbers:
            note = f"   -> {names[track.number]}"

        print(f"  {track.describe()}{note}")

    if not chosen:
        return 0

    started = time.monotonic()

    lines, method = extract(path, chosen, scale)

    print(f"Read from the file ({method}) in {time.monotonic() - started:.1f} s.")

    for track in chosen:

        print(f"  {names[track.number]}: {len(lines[track.number])} line(s)")

        if output:

            Path(output).mkdir(parents=True, exist_ok=True)

            with open(
                Path(output) / names[track.number], "w",
                encoding="utf-8", newline=""
            ) as target:
                target.write(to_srt(lines[track.number]))

    if output:
        print(f"Written in: {output}")

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
