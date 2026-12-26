# -*- mode: python ; coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)
#
# PyInstaller spec of "Easy DLNA Server.app" (macOS): the menu bar application
# and the Settings window, in one application bundle.
#
#   Contents/MacOS/easydlna-menubar    the menu bar application (main program)
#   Contents/MacOS/easydlna-settings   the Settings window (started by menubar)
#
# The server itself is not in this bundle: it is the "easydlna" command, built
# by packaging/easydlna.spec. Settings and the menu bar call it to scan the
# library. Build it on macOS:
#
#   pyinstaller --noconfirm --clean packaging/macos/menubar.spec

import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))

sys.path.insert(0, ROOT)

import app_version

# ---------------------------------------------------------
# MENU BAR APPLICATION
# ---------------------------------------------------------

menubar_analysis = Analysis(
    [os.path.join(ROOT, "menubar.py")],
    pathex=[ROOT],
    binaries=[],
    datas=[],
    hiddenimports=[
        "pystray._darwin",
        "PyObjCTools.AppHelper",
        "launchd_service",
        "service_control",
        "platform_paths",
        "process_env",
        "scan_lock",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "win32service",
        "win32serviceutil",
        "servicemanager",
    ],
    noarchive=False,
)

# ---------------------------------------------------------
# SETTINGS WINDOW
# ---------------------------------------------------------

settings_analysis = Analysis(
    [os.path.join(ROOT, "settings_window.py")],
    pathex=[ROOT],
    binaries=[],
    datas=[],
    hiddenimports=[
        "app_settings",
        "launchd_service",
        "platform_paths",
        "process_env",
        "scan_lock",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PIL",
        "pystray",
        "win32service",
        "win32serviceutil",
        "servicemanager",
    ],
    noarchive=False,
)

# Both programs share the libraries they have in common.
MERGE(
    (menubar_analysis, "menubar", "easydlna-menubar"),
    (settings_analysis, "settings_window", "easydlna-settings"),
)

menubar_pyz = PYZ(menubar_analysis.pure)
settings_pyz = PYZ(settings_analysis.pure)

menubar_exe = EXE(
    menubar_pyz,
    menubar_analysis.scripts,
    [],
    exclude_binaries=True,
    name="easydlna-menubar",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
)

settings_exe = EXE(
    settings_pyz,
    settings_analysis.scripts,
    [],
    exclude_binaries=True,
    name="easydlna-settings",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
)

collection = COLLECT(
    menubar_exe,
    menubar_analysis.binaries,
    menubar_analysis.datas,
    settings_exe,
    settings_analysis.binaries,
    settings_analysis.datas,
    strip=False,
    upx=False,
    name="easydlna-menubar",
)

FOLDER_TEXT = (
    "Easy DLNA Server needs access to this folder to share your videos "
    "with TVs and media players on your network."
)

app = BUNDLE(
    collection,
    name="Easy DLNA Server.app",
    icon=None,
    bundle_identifier="com.devaser.easydlna.menubar",
    version=app_version.__version__,
    info_plist={
        "CFBundleName": "Easy DLNA Server",
        "CFBundleDisplayName": "Easy DLNA Server",
        "CFBundleExecutable": "easydlna-menubar",
        "CFBundleShortVersionString": app_version.__version__,
        "CFBundleVersion": app_version.__version__,
        "NSHumanReadableCopyright": "Copyright (C) 2026 devaser. GPL-3.0-or-later.",
        "NSHighResolutionCapable": True,
        # A menu bar application: no icon in the Dock.
        "LSUIElement": True,
        "LSMinimumSystemVersion": "11.0",
        "NSDesktopFolderUsageDescription": FOLDER_TEXT,
        "NSDocumentsFolderUsageDescription": FOLDER_TEXT,
        "NSDownloadsFolderUsageDescription": FOLDER_TEXT,
        "NSRemovableVolumesUsageDescription": FOLDER_TEXT,
        "NSNetworkVolumesUsageDescription": FOLDER_TEXT,
    },
)
