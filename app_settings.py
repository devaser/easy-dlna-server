# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)

"""
User settings of Easy DLNA Server, stored in <data folder>/config/settings.json.

It holds the TCP port of the HTTP media server (default 8200) and the option
that hides the image subtitles (PGS) of MKV files from the TVs (off by default)
and the option that fixes the language codes of the tracks for Samsung TVs
(on by default).
The SSDP discovery port (UDP 1900) is fixed by the UPnP standard.

The port is read when the server starts, so the service must be restarted to
apply a new one. The EASYDLNA_HTTP_PORT environment variable overrides the file.
The subtitle option is read every time it is needed, so a change applies
without restarting the server.
"""

import json
import os

from platform_paths import get_data_dir


DEFAULT_HTTP_PORT = 8200

# Ports below 1024 need special privileges on Linux and macOS.
MIN_PORT = 1024
MAX_PORT = 65535

ENVIRONMENT_VARIABLE = "EASYDLNA_HTTP_PORT"

HIDE_IMAGE_SUBTITLES_KEY = "hide_image_subtitles"
FIX_LANGUAGE_CODES_KEY = "fix_language_codes"

# Extraction of the text subtitles of the videos to .srt files.
EXTRACT_SUBTITLES_KEY = "extract_subtitles"
EXTRACT_MODE_KEY = "extract_mode"
FAVORITE_LANGUAGE_KEY = "favorite_language"
FAVORITE_SDH_KEY = "favorite_sdh"
EXTRACT_ONLY_NON_MKV_KEY = "extract_only_non_mkv"
EXTRACT_LOCATION_KEY = "extract_location"

EXTRACT_FALLBACK_KEY = "extract_fallback"
CLEAN_SUBTITLE_CODES_KEY = "clean_subtitle_codes"

EXTRACT_FALLBACKS = ("first", "none")
EXTRACT_MODES = ("favorite", "all")
EXTRACT_LOCATIONS = ("data", "movie")


def settings_file():

    return get_data_dir() / "config" / "settings.json"


def validate_port(value):
    """Return the port as an int, or raise ValueError with a clear message."""

    try:
        port = int(str(value).strip())

    except ValueError:
        raise ValueError("The port must be a number.")

    if not MIN_PORT <= port <= MAX_PORT:
        raise ValueError(
            f"The port must be between {MIN_PORT} and {MAX_PORT}."
        )

    return port


def load_settings():

    try:
        data = json.loads(settings_file().read_text(encoding="utf-8"))

    except (OSError, ValueError):
        return {}

    return data if isinstance(data, dict) else {}


def save_settings(settings):

    path = settings_file()

    path.parent.mkdir(parents=True, exist_ok=True)

    temporary_file = path.with_suffix(".tmp")

    temporary_file.write_text(
        json.dumps(settings, indent=4) + "\n",
        encoding="utf-8"
    )

    os.replace(temporary_file, path)


def http_port_source():
    """Where the current port comes from: environment, file or default."""

    try:
        validate_port(os.environ[ENVIRONMENT_VARIABLE])
        return f"environment variable {ENVIRONMENT_VARIABLE}"
    except (KeyError, ValueError):
        pass

    try:
        validate_port(load_settings()["http_port"])
        return "settings file"
    except (KeyError, ValueError):
        pass

    return "default"


def get_http_port():

    try:
        return validate_port(os.environ[ENVIRONMENT_VARIABLE])
    except (KeyError, ValueError):
        pass

    try:
        return validate_port(load_settings()["http_port"])
    except (KeyError, ValueError):
        pass

    return DEFAULT_HTTP_PORT


def set_http_port(port):

    port = validate_port(port)

    settings = load_settings()
    settings["http_port"] = port

    save_settings(settings)

    return port


def get_hide_image_subtitles():
    """
    True when the image subtitles (PGS, VobSub, DVB) of MKV files must be
    hidden from the TVs. Off by default.
    """

    return load_settings().get(HIDE_IMAGE_SUBTITLES_KEY) is True


def set_hide_image_subtitles(enabled):

    settings = load_settings()
    settings[HIDE_IMAGE_SUBTITLES_KEY] = bool(enabled)

    save_settings(settings)

    return bool(enabled)


def get_fix_language_codes():
    """
    True when the language codes of the tracks of MKV files that a Samsung TV
    does not know must be changed, as the file is sent, to codes that it
    knows (see media/mkv_lang.py). On by default.
    """

    return load_settings().get(FIX_LANGUAGE_CODES_KEY) is not False


def set_fix_language_codes(enabled):

    settings = load_settings()
    settings[FIX_LANGUAGE_CODES_KEY] = bool(enabled)

    save_settings(settings)

    return bool(enabled)


def get_extract_subtitles():
    """True when the text subtitles of the videos are extracted to .srt files."""

    return load_settings().get(EXTRACT_SUBTITLES_KEY) is True


def get_extract_mode():
    """"favorite": one subtitle, in the favorite language. "all": every one."""

    value = load_settings().get(EXTRACT_MODE_KEY)

    return value if value in EXTRACT_MODES else "favorite"


def get_favorite_language():
    """Code of the favorite language ("es"), or "" for the first track."""

    value = load_settings().get(FAVORITE_LANGUAGE_KEY)

    return value.strip().lower() if isinstance(value, str) else ""


def get_favorite_sdh():
    """True to prefer the SDH (hearing impaired) version of the subtitle."""

    return load_settings().get(FAVORITE_SDH_KEY) is True


def get_extract_only_non_mkv():
    """True to extract only from videos that are not MKV (MP4...)."""

    return load_settings().get(EXTRACT_ONLY_NON_MKV_KEY) is True


def get_extract_location():
    """"data": in the data folder. "movie": next to the video."""

    value = load_settings().get(EXTRACT_LOCATION_KEY)

    return value if value in EXTRACT_LOCATIONS else "data"


def get_extract_fallback():
    """
    What to extract when the video has no subtitle in the preferred language:
    "first" (the first subtitle of the video) or "none".
    """

    value = load_settings().get(EXTRACT_FALLBACK_KEY)

    return value if value in EXTRACT_FALLBACKS else "first"


def get_clean_subtitle_codes():
    """
    True to remove, from the extracted subtitles, the codes that a TV shows as
    text (like {\\an8}). On by default.
    """

    return load_settings().get(CLEAN_SUBTITLE_CODES_KEY) is not False


def set_extract_options(
    enabled,
    mode,
    language,
    sdh,
    only_non_mkv,
    location,
    fallback=None,
    clean=None
):
    """Save the options of the extraction. fallback and clean are left as
    they are when they are not given."""

    settings = load_settings()

    settings[EXTRACT_SUBTITLES_KEY] = bool(enabled)
    settings[EXTRACT_MODE_KEY] = mode if mode in EXTRACT_MODES else "favorite"
    settings[FAVORITE_LANGUAGE_KEY] = str(language or "").strip().lower()
    settings[FAVORITE_SDH_KEY] = bool(sdh)
    settings[EXTRACT_ONLY_NON_MKV_KEY] = bool(only_non_mkv)
    settings[EXTRACT_LOCATION_KEY] = (
        location if location in EXTRACT_LOCATIONS else "data"
    )

    if fallback is not None:
        settings[EXTRACT_FALLBACK_KEY] = (
            fallback if fallback in EXTRACT_FALLBACKS else "first"
        )

    if clean is not None:
        settings[CLEAN_SUBTITLE_CODES_KEY] = bool(clean)

    save_settings(settings)
