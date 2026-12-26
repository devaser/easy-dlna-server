# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)

"""
Makes a small .mkv file whose subtitle tracks have different language codes,
to see on a TV which codes it understands. Needs ffmpeg in the PATH.

  python make_lang_probe.py                   the default list of codes
  python make_lang_probe.py cze ces cs ...    the codes you give
  python make_lang_probe.py --out D:\\pelis2\\probe.mkv ...

The file has ten seconds of video, one short subtitle line in every track,
and tracks in the order of the list. The title of each track is its code, but
a TV may not show it: compare the languages it lists with the list that this
program prints.
"""

import subprocess
import sys
import tempfile

from pathlib import Path


# Czech, Swedish, Turkish and Finnish, written in several ways, and a few
# languages that a Samsung TV is known to show well, as a reference.
DEFAULT_CODES = [
    "eng", "spa", "fre", "ger",
    "cze", "ces", "cs", "cz",
    "swe", "sv", "sve",
    "tur", "tr",
    "fin", "fi",
    "fra", "deu", "es", "en", "fr", "de",
]


def main(argv):

    codes = []
    output = "probe_lang.mkv"

    rest = iter(argv[1:])

    for argument in rest:

        if argument == "--out":
            output = next(rest, output)
        else:
            codes.append(argument)

    if not codes:
        codes = DEFAULT_CODES

    with tempfile.TemporaryDirectory() as folder:

        subtitle = Path(folder) / "line.srt"

        subtitle.write_text(
            "1\n00:00:01,000 --> 00:00:04,000\nProbe line\n\n",
            encoding="utf-8"
        )

        command = [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=d=10:s=640x360:r=25",
            "-f", "lavfi", "-i", "sine=d=10",
            "-i", str(subtitle),
            "-map", "0:v", "-map", "1:a"
        ]

        for _ in codes:
            command += ["-map", "2:0"]

        command += [
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-c:s", "srt"
        ]

        for index, code in enumerate(codes):
            command += [
                f"-metadata:s:s:{index}", f"language={code}",
                f"-metadata:s:s:{index}", f"title={code}"
            ]

        command.append(output)

        try:
            result = subprocess.run(command, capture_output=True, text=True)

        except OSError as error:
            print(f"Could not run ffmpeg: {error}")
            return 1

        if result.returncode != 0:
            print(result.stderr.strip())
            return 1

    print(f"Written: {output}")
    print("Tracks in this order:")

    for index, code in enumerate(codes, 1):
        print(f"  {index:2}  {code}")

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
