# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 devaser (https://github.com/devaser)


import json
import os
import shutil
import subprocess
import sys
import tkinter as tk

from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from app_settings import (
    DEFAULT_HTTP_PORT,
    MAX_PORT,
    MIN_PORT,
    get_clean_subtitle_codes,
    get_extract_fallback,
    get_extract_location,
    get_extract_mode,
    get_extract_only_non_mkv,
    get_extract_subtitles,
    get_favorite_language,
    get_favorite_sdh,
    get_fix_language_codes,
    get_hide_image_subtitles,
    get_http_port,
    set_extract_options,
    set_fix_language_codes,
    set_hide_image_subtitles,
    set_http_port,
    validate_port
)
from platform_paths import get_data_dir
from process_env import clean_environment
from scan_lock import SCAN_BUSY_EXIT_CODE


DATA_DIR = get_data_dir()

CONFIG_DIR = DATA_DIR / "config"
CONFIG_FILE = CONFIG_DIR / "shared_folders.json"

LOG_DIR = DATA_DIR / "logs"
SCAN_LOG_FILE = LOG_DIR / "scan.log"


# ---------------------------------------------------------
# LIBRARY SCANNER
# ---------------------------------------------------------

FROZEN = getattr(sys, "frozen", False)

BASE_DIR = (
    Path(sys.executable).resolve().parent
    if FROZEN
    else Path(__file__).resolve().parent
)

SCAN_EXECUTABLE = BASE_DIR / "EasyDLNAScanner.exe"
SCAN_SCRIPT = BASE_DIR / "scan_library.py"

# Linux and macOS: where the packages install the "easydlna" command. An
# application started from Finder has a short PATH, so these are tried too.
EASYDLNA_COMMAND_CANDIDATES = (
    "/usr/local/bin/easydlna",
    "/usr/local/lib/easydlna/easydlna",
    "/usr/bin/easydlna"
)

SCAN_POLL_INTERVAL_MS = 1000

SERVICE_NAME = "EasyDLNAServer"

CREATE_NO_WINDOW = getattr(
    subprocess,
    "CREATE_NO_WINDOW",
    0
)


def easydlna_command():

    """
    The installed "easydlna" command (Linux and macOS). It is not the
    program running this window, which is only the Settings application.
    """

    found = shutil.which("easydlna")

    candidates = ([found] if found else []) + list(
        EASYDLNA_COMMAND_CANDIDATES
    )

    for candidate in candidates:

        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate

    raise FileNotFoundError(
        "The easydlna command was not found. "
        "Install the Easy DLNA Server package."
    )


def restart_macos_service():

    """
    Restarts the macOS LaunchAgent without waiting for it. Returns False if
    the service is not installed or launchctl cannot be run.
    """

    if sys.platform != "darwin":
        return False

    import launchd_service

    if not launchd_service.is_installed():
        return False

    try:
        subprocess.Popen(
            launchd_service.control_command("restart"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=clean_environment()
        )

    except OSError:
        return False

    return True


HIDE_PGS_HELP = (
    "Image subtitles (PGS) are not normally compatible with TVs. When a "
    "file has them, the TV does not announce the language of the text "
    "subtitles (at least on Samsung TVs), so they are listed without their "
    "language.\n\n"
    "With this option on, the image subtitles are hidden from the TV and "
    "each text subtitle shows its language. The files are never modified."
)

FIX_LANGUAGE_HELP = (
    "Many MKV files use language codes that some Samsung TVs do not know "
    "(for example Czech, Swedish or Turkish), and the TV lists those tracks "
    "as Language 1, Language 2...\n\n"
    "With this option on, the server sends the two letter code that the TV "
    "understands, so the name of the language is shown. The files are never "
    "modified."
)

EXTRACT_HELP = (
    "Extracts the text subtitles of your videos to .srt files, which the "
    "server offers to the TV as external subtitles.\n\n"
    "A Samsung TV can show only one external subtitle, so the preferred "
    "language option is the recommended one for those TVs. External "
    "subtitles also sometimes have a better sync than the ones inside the "
    "video file.\n\n"
    "The subtitle of your preferred language is saved without the language "
    "in its file name, because that is the one a Samsung TV reads. A video "
    "that already has an .srt file of its own is left alone. The video "
    "files are never modified."
)

CLEAN_HELP = (
    "Some subtitles carry codes of position and style, such as {\\an8}, or "
    "HTML tags like <font>, that many TVs do not understand and show as "
    "text.\n\n"
    "With this option on they are removed from the extracted subtitles. "
    "Bold, italic and underline are kept."
)

FIRST_TRACK_LABEL = "First subtitle track of the file"

# The languages of the list of preferred languages: (code, name). English
# goes first and the others in alphabetical order. A code with a region
# ("es-ES") chooses the track of that region.
_OTHER_LANGUAGES = [
    ("ar", "Arabic"), ("bn", "Bengali"), ("bg", "Bulgarian"),
    ("zh", "Chinese"), ("zh-Hans", "Chinese (Simplified)"),
    ("zh-Hant", "Chinese (Traditional)"), ("hr", "Croatian"),
    ("cs", "Czech"), ("da", "Danish"), ("nl", "Dutch"),
    ("et", "Estonian"), ("tl", "Filipino"), ("fi", "Finnish"),
    ("fr", "French"), ("de", "German"), ("el", "Greek"),
    ("he", "Hebrew"), ("hi", "Hindi"), ("hu", "Hungarian"),
    ("is", "Icelandic"), ("id", "Indonesian"), ("it", "Italian"),
    ("ja", "Japanese"), ("ko", "Korean"), ("lv", "Latvian"),
    ("lt", "Lithuanian"), ("ms", "Malay"), ("no", "Norwegian"),
    ("fa", "Persian"), ("pl", "Polish"), ("pt", "Portuguese"),
    ("pt-BR", "Portuguese (Brazil)"), ("pt-PT", "Portuguese (Portugal)"),
    ("ro", "Romanian"), ("ru", "Russian"), ("sr", "Serbian"),
    ("sk", "Slovak"), ("sl", "Slovenian"), ("es", "Spanish"),
    ("es-419", "Spanish (Latin America)"), ("es-ES", "Spanish (Spain)"),
    ("sv", "Swedish"), ("ta", "Tamil"), ("te", "Telugu"),
    ("th", "Thai"), ("tr", "Turkish"), ("uk", "Ukrainian"),
    ("ur", "Urdu"), ("vi", "Vietnamese")
]

FAVORITE_LANGUAGES = [("en", "English")] + sorted(
    _OTHER_LANGUAGES,
    key=lambda language: language[1]
)


def language_label(code):

    """The name shown for a language code ("" is the first track)."""

    if not code:
        return FIRST_TRACK_LABEL

    for known, name in FAVORITE_LANGUAGES:

        if known.lower() == code.lower():
            return name

    # A code written by hand in settings.json that the list does not have.
    return code


def language_code(label):

    label = label.strip()

    if label == FIRST_TRACK_LABEL or not label:
        return ""

    for known, name in FAVORITE_LANGUAGES:

        if name == label:
            return known

    return label.lower()


def language_labels(current_code):

    labels = [FIRST_TRACK_LABEL] + [name for _, name in FAVORITE_LANGUAGES]

    shown = language_label(current_code)

    if shown not in labels:
        labels.append(shown)

    return labels


def make_help_label(parent):

    """
    The blue "?" that shows an explanation when the mouse stays over it. The
    cursor is optional: not every system (macOS, for example) has all the
    cursors that Tk names, and a missing one must not stop the window.
    """

    label = ttk.Label(
        parent,
        text="?",
        font=("Segoe UI", 10, "bold"),
        foreground="#1a5fb4"
    )

    for cursor in ("question_arrow", "pointinghand", "hand2"):

        try:
            label.configure(cursor=cursor)
            break

        except tk.TclError:
            continue

    return label


class ScrollableFrame(ttk.Frame):

    """A frame with a scroll bar for content that is taller than the window."""

    def __init__(self, parent):

        super().__init__(parent)

        background = ttk.Style().lookup("TFrame", "background") or None

        self.canvas = tk.Canvas(
            self,
            highlightthickness=0,
            borderwidth=0,
            background=background
        )

        scrollbar = ttk.Scrollbar(
            self,
            orient="vertical",
            command=self.canvas.yview
        )

        self.inner = ttk.Frame(self.canvas, padding=12)

        self.window = self.canvas.create_window(
            (0, 0),
            window=self.inner,
            anchor="nw"
        )

        self.canvas.configure(yscrollcommand=scrollbar.set)

        self.canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.inner.bind("<Configure>", self.resize_content)
        self.canvas.bind("<Configure>", self.resize_window)

        # The mouse wheel scrolls while the pointer is over the frame.
        self.bind("<Enter>", self.bind_wheel)
        self.bind("<Leave>", self.unbind_wheel)

    def resize_content(self, event=None):

        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def resize_window(self, event):

        self.canvas.itemconfigure(self.window, width=event.width)

    def bind_wheel(self, event=None):

        self.canvas.bind_all("<MouseWheel>", self.on_wheel)
        self.canvas.bind_all("<Button-4>", self.on_wheel)
        self.canvas.bind_all("<Button-5>", self.on_wheel)

    def unbind_wheel(self, event=None):

        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")

    def on_wheel(self, event):

        # Nothing to scroll when everything fits.
        if self.inner.winfo_reqheight() <= self.canvas.winfo_height():
            return

        if event.num == 4:
            steps = -1

        elif event.num == 5:
            steps = 1

        else:
            steps = -1 if event.delta > 0 else 1

        self.canvas.yview_scroll(steps, "units")


class HoverTip:

    """
    Shows a text in a small window when the mouse stays over a widget for a
    moment, and hides it when the mouse leaves.
    """

    DELAY_MS = 500

    def __init__(self, widget, text, wraplength=380):

        self.widget = widget
        self.text = text
        self.wraplength = wraplength

        self.after_id = None
        self.window = None

        widget.bind("<Enter>", self.schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")
        widget.bind("<Destroy>", self.hide, add="+")

    def schedule(self, event=None):

        self.cancel()

        self.after_id = self.widget.after(self.DELAY_MS, self.show)

    def cancel(self):

        if self.after_id is not None:

            try:
                self.widget.after_cancel(self.after_id)
            except tk.TclError:
                pass

            self.after_id = None

    def show(self):

        self.after_id = None

        if self.window is not None:
            return

        window = tk.Toplevel(self.widget)
        window.wm_overrideredirect(True)

        tk.Label(
            window,
            text=self.text,
            justify="left",
            wraplength=self.wraplength,
            background="#ffffe0",
            foreground="#000000",
            relief="solid",
            borderwidth=1,
            padx=10,
            pady=8,
            font=("Segoe UI", 9)
        ).pack()

        window.update_idletasks()

        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 8

        # Keep it inside the screen.
        x = max(
            0,
            min(x, self.widget.winfo_screenwidth() - window.winfo_reqwidth() - 8)
        )

        window.wm_geometry(f"+{x}+{y}")

        self.window = window

    def hide(self, event=None):

        self.cancel()

        if self.window is not None:

            try:
                self.window.destroy()
            except tk.TclError:
                pass

            self.window = None


class SharedFoldersApp:

    def __init__(self, root):

        self.root = root
        self.root.title("Easy DLNA Server - Settings")
        self.root.geometry("760x720")
        self.root.minsize(680, 560)
        self.root.resizable(True, True)

        self.folders = []

        self.scan_process = None
        self.scan_message = ""

        self.create_interface()
        self.load_folders()

    # -----------------------------------------------------
    # INTERFACE
    # -----------------------------------------------------

    def create_interface(self):

        main_frame = ttk.Frame(
            self.root,
            padding=18
        )
        main_frame.pack(fill="both", expand=True)

        ttk.Label(
            main_frame,
            text="Easy DLNA Server",
            font=("Segoe UI", 18, "bold")
        ).pack(anchor="w", pady=(0, 5))

        ttk.Label(
            main_frame,
            text="Manage your shared folders and options."
        ).pack(anchor="w", pady=(0, 14))

        # Status and buttons are packed after the tabs, but the tabs take
        # all the free space.
        notebook = ttk.Notebook(main_frame)
        notebook.pack(fill="both", expand=True)

        general_tab = ttk.Frame(notebook, padding=12)
        subtitles_scroll = ScrollableFrame(notebook)

        # The widgets of the tab go inside the scrollable area.
        subtitles_tab = subtitles_scroll.inner

        notebook.add(general_tab, text="General")
        notebook.add(subtitles_scroll, text="Subtitles")

        folders_frame = ttk.LabelFrame(
            general_tab,
            text="Shared folders",
            padding=12
        )
        folders_frame.pack(fill="both", expand=True)

        list_frame = ttk.Frame(folders_frame)
        list_frame.pack(fill="both", expand=True)

        self.folder_list = tk.Listbox(
            list_frame,
            font=("Segoe UI", 10),
            selectmode=tk.SINGLE,
            activestyle="none",
            borderwidth=1,
            relief="solid"
        )

        scrollbar = ttk.Scrollbar(
            list_frame,
            orient="vertical",
            command=self.folder_list.yview
        )

        self.folder_list.configure(
            yscrollcommand=scrollbar.set
        )

        self.folder_list.pack(
            side="left",
            fill="both",
            expand=True
        )

        scrollbar.pack(
            side="right",
            fill="y"
        )

        buttons_frame = ttk.Frame(folders_frame)
        buttons_frame.pack(
            fill="x",
            pady=(12, 0)
        )

        ttk.Button(
            buttons_frame,
            text="Add Folder",
            command=self.add_folder
        ).pack(side="left", padx=(0, 8))

        ttk.Button(
            buttons_frame,
            text="Remove Selected",
            command=self.remove_folder
        ).pack(side="left")

        server_frame = ttk.LabelFrame(
            general_tab,
            text="Server",
            padding=12
        )
        server_frame.pack(fill="x", pady=(12, 0))

        ttk.Label(
            server_frame,
            text="HTTP port:"
        ).pack(side="left")

        self.port_var = tk.StringVar(value=str(get_http_port()))

        ttk.Spinbox(
            server_frame,
            from_=MIN_PORT,
            to=MAX_PORT,
            textvariable=self.port_var,
            width=8
        ).pack(side="left", padx=(8, 12))

        ttk.Label(
            server_frame,
            text=(
                f"Default {DEFAULT_HTTP_PORT}. "
                "The server restarts to apply a new port."
            ),
            foreground="gray"
        ).pack(side="left")

        subtitles_frame = ttk.LabelFrame(
            subtitles_tab,
            text="Image subtitles",
            padding=12
        )
        subtitles_frame.pack(fill="x")

        self.hide_var = tk.BooleanVar(value=get_hide_image_subtitles())

        hide_row = ttk.Frame(subtitles_frame)
        hide_row.pack(anchor="w")

        ttk.Checkbutton(
            hide_row,
            text="Hide image subtitles (PGS) in MKV files "
                 "(Recommended ON for TVs)",
            variable=self.hide_var
        ).pack(side="left")

        help_label = make_help_label(hide_row)
        help_label.pack(side="left", padx=(8, 0))

        HoverTip(help_label, HIDE_PGS_HELP)

        language_frame = ttk.LabelFrame(
            subtitles_tab,
            text="Language names",
            padding=12
        )
        language_frame.pack(fill="x", pady=(12, 0))

        self.fix_var = tk.BooleanVar(value=get_fix_language_codes())

        fix_row = ttk.Frame(language_frame)
        fix_row.pack(anchor="w")

        ttk.Checkbutton(
            fix_row,
            text="Fix the language names of the tracks "
                 "(Recommended ON for Samsung TVs)",
            variable=self.fix_var
        ).pack(side="left")

        fix_help = make_help_label(fix_row)
        fix_help.pack(side="left", padx=(8, 0))

        HoverTip(fix_help, FIX_LANGUAGE_HELP)

        extract_frame = ttk.LabelFrame(
            subtitles_tab,
            text="External subtitles (.srt)",
            padding=12
        )
        extract_frame.pack(fill="x", pady=(12, 0))

        self.extract_var = tk.BooleanVar(value=get_extract_subtitles())
        self.scope_var = tk.StringVar(
            value="non_mkv" if get_extract_only_non_mkv() else "all"
        )
        self.mode_var = tk.StringVar(value=get_extract_mode())
        self.sdh_var = tk.BooleanVar(value=get_favorite_sdh())
        self.fallback_var = tk.StringVar(value=get_extract_fallback())
        self.location_var = tk.StringVar(value=get_extract_location())
        self.clean_var = tk.BooleanVar(value=get_clean_subtitle_codes())

        preferred_code = get_favorite_language()

        self.language_var = tk.StringVar(value=language_label(preferred_code))

        extract_row = ttk.Frame(extract_frame)
        extract_row.pack(anchor="w")

        ttk.Checkbutton(
            extract_row,
            text="Extract the text subtitles to external .srt files",
            variable=self.extract_var,
            command=self.update_extract_state
        ).pack(side="left")

        extract_help = make_help_label(extract_row)
        extract_help.pack(side="left", padx=(8, 0))

        HoverTip(extract_help, EXTRACT_HELP)

        ttk.Label(
            extract_frame,
            text=(
                "Done in the background after each scan. "
                "The first time it can take a while."
            ),
            foreground="gray"
        ).pack(anchor="w", pady=(4, 8))

        # Every control that is used only when the extraction is on.
        self.extract_widgets = []

        options = ttk.Frame(extract_frame)
        options.pack(anchor="w", padx=(22, 0))

        def group(title):

            ttk.Label(
                options,
                text=title,
                font=("Segoe UI", 9, "bold")
            ).pack(anchor="w", pady=(10, 2))

        def radio(text, variable, value):

            widget = ttk.Radiobutton(
                options,
                text=text,
                variable=variable,
                value=value
            )
            widget.pack(anchor="w", padx=(12, 0))
            self.extract_widgets.append(widget)

        group("Extract from")
        radio("All the videos (MKV, MP4...)", self.scope_var, "all")
        radio(
            "Only MP4 and the other formats that are not MKV",
            self.scope_var,
            "non_mkv"
        )

        ttk.Label(
            options,
            text=(
                "Samsung TVs show the subtitles inside MKV files, "
                "but not the ones inside MP4 files."
            ),
            foreground="gray"
        ).pack(anchor="w", padx=(12, 0))

        group("Which subtitles")
        radio(
            "Only my preferred language (Recommended for Samsung TVs)",
            self.mode_var,
            "favorite"
        )
        radio("All the subtitles", self.mode_var, "all")

        language_row = ttk.Frame(options)
        language_row.pack(anchor="w", padx=(12, 0), pady=(8, 0))

        ttk.Label(language_row, text="Preferred language:").pack(side="left")

        self.language_box = ttk.Combobox(
            language_row,
            textvariable=self.language_var,
            values=language_labels(preferred_code),
            state="readonly",
            width=32
        )
        self.language_box.pack(side="left", padx=(8, 0))

        sdh_check = ttk.Checkbutton(
            options,
            text="Prefer the SDH version (for the hearing impaired)",
            variable=self.sdh_var
        )
        sdh_check.pack(anchor="w", padx=(12, 0), pady=(6, 0))
        self.extract_widgets.append(sdh_check)

        ttk.Label(
            options,
            text=(
                "The preferred language is also the one saved without a "
                "language in its name."
            ),
            foreground="gray"
        ).pack(anchor="w", padx=(12, 0), pady=(4, 0))

        group("If the video has no subtitle in that language")
        radio("Extract its first subtitle", self.fallback_var, "first")
        radio("Extract nothing", self.fallback_var, "none")

        group("Save the subtitles")
        radio(
            "In the data folder (default, keeps your folders clean)",
            self.location_var,
            "data"
        )
        radio("Next to the video", self.location_var, "movie")

        group("Format")

        clean_row = ttk.Frame(options)
        clean_row.pack(anchor="w", padx=(12, 0))

        clean_check = ttk.Checkbutton(
            clean_row,
            text="Remove the codes that TVs do not understand (Recommended)",
            variable=self.clean_var
        )
        clean_check.pack(side="left")
        self.extract_widgets.append(clean_check)

        clean_help = make_help_label(clean_row)
        clean_help.pack(side="left", padx=(8, 0))

        HoverTip(clean_help, CLEAN_HELP)

        self.update_extract_state()

        ttk.Label(
            language_frame,
            text="Applied as the file is sent. No restart needed.",
            foreground="gray"
        ).pack(anchor="w", pady=(4, 0))

        ttk.Label(
            subtitles_frame,
            text=(
                "Each MKV is analysed once in the background. The first "
                "scan takes a little longer. No restart needed."
            ),
            foreground="gray"
        ).pack(anchor="w", pady=(4, 0))

        self.status_label = ttk.Label(
            main_frame,
            text="0 shared folders",
            foreground="gray"
        )
        self.status_label.pack(
            anchor="w",
            pady=(10, 0)
        )

        bottom_frame = ttk.Frame(main_frame)
        bottom_frame.pack(
            fill="x",
            pady=(18, 0)
        )

        ttk.Button(
            bottom_frame,
            text="Save Changes",
            command=self.save_settings
        ).pack(side="right")

        ttk.Button(
            bottom_frame,
            text="Close",
            command=self.root.destroy
        ).pack(side="right", padx=(0, 8))

    # -----------------------------------------------------
    # LOAD FOLDERS
    # -----------------------------------------------------

    def load_folders(self):

        CONFIG_DIR.mkdir(
            parents=True,
            exist_ok=True
        )

        if not CONFIG_FILE.exists():
            self.refresh_list()
            return

        try:

            with open(
                CONFIG_FILE,
                "r",
                encoding="utf-8"
            ) as file:
                data = json.load(file)

            if not isinstance(data, list):
                raise ValueError(
                    "Invalid shared folders configuration."
                )

            for folder in data:

                if not isinstance(folder, str):
                    continue

                path = Path(folder).expanduser()

                if path.is_dir() and not self.is_duplicate(path):
                    self.folders.append(path.resolve())

            self.refresh_list()

        except (
            OSError,
            json.JSONDecodeError,
            ValueError
        ) as error:

            messagebox.showerror(
                "Configuration Error",
                f"Could not load shared folders:\n\n{error}"
            )

    # -----------------------------------------------------
    # FOLDER MANAGEMENT
    # -----------------------------------------------------

    def is_duplicate(self, folder):

        normalized = str(folder.resolve()).casefold()

        return any(
            str(existing.resolve()).casefold() == normalized
            for existing in self.folders
        )

    def add_folder(self):

        selected_folder = filedialog.askdirectory(
            title="Select a folder to share",
            mustexist=True
        )

        if not selected_folder:
            return

        folder = Path(selected_folder).resolve()

        if self.is_duplicate(folder):

            messagebox.showinfo(
                "Already Added",
                "This folder is already in the shared folders list."
            )
            return

        self.folders.append(folder)
        self.refresh_list()

    def remove_folder(self):

        selection = self.folder_list.curselection()

        if not selection:

            messagebox.showwarning(
                "No Selection",
                "Select a folder first."
            )
            return

        index = selection[0]
        folder = self.folders[index]

        if not messagebox.askyesno(
            "Remove Folder",
            f"Remove this shared folder?\n\n{folder}"
        ):
            return

        self.folders.pop(index)
        self.refresh_list()

    def refresh_list(self):

        self.folder_list.delete(0, tk.END)

        for folder in self.folders:

            self.folder_list.insert(
                tk.END,
                f"{folder.name}    ({folder})"
            )

        self.update_status()

    def scan_is_running(self):

        return (
            self.scan_process is not None
            and self.scan_process.poll() is None
        )

    def update_status(self):

        text = f"{len(self.folders)} shared folder(s)"

        if self.scan_is_running():
            text += " - scanning library..."

        elif self.scan_message:
            text += f" - {self.scan_message}"

        self.status_label.config(text=text)

    # -----------------------------------------------------
    # LIBRARY SCAN
    # -----------------------------------------------------

    def scan_command(self):

        # Linux and macOS: the scanner is the "scan" command of easydlna.
        if os.name != "nt":

            if FROZEN:
                return [easydlna_command(), "scan"]

            return [
                sys.executable,
                str(BASE_DIR / "easydlna.py"),
                "scan"
            ]

        if FROZEN:

            if not SCAN_EXECUTABLE.is_file():
                raise FileNotFoundError(
                    f"Scanner application not found: "
                    f"{SCAN_EXECUTABLE}"
                )

            return [str(SCAN_EXECUTABLE)]

        if not SCAN_SCRIPT.is_file():
            raise FileNotFoundError(
                f"Scanner script not found: {SCAN_SCRIPT}"
            )

        return [sys.executable, str(SCAN_SCRIPT)]

    def start_scan(self):

        """
        Starts the library scanner in the background and returns a message
        that says what happened. The scanner keeps running if this window is
        closed; its output goes to scan.log.
        """

        if not self.folders:
            return "There are no shared folders, so no scan was started."

        if self.scan_is_running():
            return "A library scan is already running."

        try:

            command = self.scan_command()

            SCAN_LOG_FILE.parent.mkdir(
                parents=True,
                exist_ok=True
            )

            with open(
                SCAN_LOG_FILE,
                "a",
                encoding="utf-8"
            ) as log:

                log.write("\n--- Scan started from Settings ---\n")
                log.flush()

                self.scan_process = subprocess.Popen(
                    command,
                    cwd=str(BASE_DIR),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=CREATE_NO_WINDOW,
                    env=(
                        clean_environment()
                        if os.name != "nt"
                        else None
                    )
                )

        except OSError as error:

            self.scan_process = None
            self.scan_message = "Library scan could not be started."
            self.update_status()

            return f"Could not start the library scan:\n{error}"

        self.scan_message = ""
        self.update_status()

        self.root.after(
            SCAN_POLL_INTERVAL_MS,
            self.check_scan
        )

        return (
            "The library scan started in the background. "
            "You can close this window."
        )

    def check_scan(self):

        process = self.scan_process

        if process is None:
            return

        code = process.poll()

        if code is None:

            self.root.after(
                SCAN_POLL_INTERVAL_MS,
                self.check_scan
            )
            return

        self.scan_process = None

        if code == 0:
            self.scan_message = "library scan finished."
        elif code == SCAN_BUSY_EXIT_CODE:
            self.scan_message = "another library scan is already running."
        else:
            self.scan_message = (
                f"library scan failed (exit code {code}). "
                f"See scan.log."
            )

        self.update_status()

    # -----------------------------------------------------
    # SAVE FOLDERS
    # -----------------------------------------------------

    def save_folders(self):

        CONFIG_DIR.mkdir(
            parents=True,
            exist_ok=True
        )

        folders_data = [
            str(folder.resolve())
            for folder in self.folders
        ]

        temporary_file = CONFIG_FILE.with_suffix(".tmp")

        with open(
            temporary_file,
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                folders_data,
                file,
                indent=4,
                ensure_ascii=False
            )

        os.replace(
            temporary_file,
            CONFIG_FILE
        )

    def apply_port(self, port):

        """
        Saves a new HTTP port and restarts the service so it uses it.
        Returns a message for the user, or "" if the port did not change.
        """

        if port == get_http_port():
            return ""

        try:
            set_http_port(port)

        except OSError as error:
            return f"The new HTTP port could not be saved: {error}"

        if os.name != "nt":

            # macOS: restart the LaunchAgent, as the service does on Windows.
            if restart_macos_service():
                return (
                    f"The HTTP port is now {port}. The server is "
                    "restarting to apply it."
                )

            return (
                f"The HTTP port is now {port}. Restart the service to "
                "apply it: easydlna restart"
            )

        try:
            subprocess.Popen(
                [
                    "cmd.exe", "/c",
                    f"net stop {SERVICE_NAME} & net start {SERVICE_NAME}"
                ],
                creationflags=CREATE_NO_WINDOW
            )

        except OSError:
            return (
                f"The HTTP port is now {port}. Restart the server to "
                "apply it."
            )

        return (
            f"The HTTP port is now {port}. The server is restarting to "
            "apply it."
        )

    def apply_hide_option(self, enabled):

        """
        Saves the option that hides the image subtitles. The server reads it
        while it runs, so no restart is needed. Returns a message for the
        user, or "" if the option did not change.
        """

        if enabled == get_hide_image_subtitles():
            return ""

        try:
            set_hide_image_subtitles(enabled)

        except OSError as error:
            return f"The subtitle option could not be saved: {error}"

        if enabled:
            return (
                "Image subtitles (PGS) of MKV files will be hidden. The "
                "server analyses each MKV in the background, so a movie is "
                "hidden once it has been analysed."
            )

        return "Image subtitles (PGS) are shown again."

    def update_extract_state(self):

        """The options of the extraction are used only when it is on."""

        enabled = bool(self.extract_var.get())

        for widget in self.extract_widgets:
            widget.state(["!disabled"] if enabled else ["disabled"])

        self.language_box.state(
            ["!disabled", "readonly"] if enabled else ["disabled"]
        )

    def apply_extract_options(self):

        """
        Saves the options of the extraction of subtitles. The server reads
        them while it runs and applies them in the scan that follows, so no
        restart is needed. Returns a message for the user, or "" if nothing
        changed.
        """

        new = (
            bool(self.extract_var.get()),
            self.mode_var.get(),
            language_code(self.language_var.get()).lower(),
            bool(self.sdh_var.get()),
            self.scope_var.get() == "non_mkv",
            self.location_var.get(),
            self.fallback_var.get(),
            bool(self.clean_var.get())
        )

        old = (
            get_extract_subtitles(),
            get_extract_mode(),
            get_favorite_language(),
            get_favorite_sdh(),
            get_extract_only_non_mkv(),
            get_extract_location(),
            get_extract_fallback(),
            get_clean_subtitle_codes()
        )

        if new == old:
            return ""

        try:
            set_extract_options(*new)

        except OSError as error:
            return f"The subtitle options could not be saved: {error}"

        if new[0]:
            return (
                "The subtitles will be extracted to .srt files in the "
                "background."
            )

        return "The extracted subtitles are removed."

    def apply_fix_option(self, enabled):

        """
        Saves the option that fixes the language codes of the tracks. The
        server reads it while it runs, so no restart is needed. Returns a
        message for the user, or "" if the option did not change.
        """

        if enabled == get_fix_language_codes():
            return ""

        try:
            set_fix_language_codes(enabled)

        except OSError as error:
            return f"The language option could not be saved: {error}"

        if enabled:
            return "The language names of the tracks will be fixed."

        return "The language codes are sent as they are in the files."

    def save_settings(self):

        try:
            port = validate_port(self.port_var.get())

        except ValueError as error:

            messagebox.showerror(
                "Invalid Port",
                str(error)
            )
            return

        try:

            self.save_folders()

        except OSError as error:

            messagebox.showerror(
                "Save Error",
                f"Could not save shared folders:\n\n{error}"
            )
            return

        port_message = self.apply_port(port)

        hide_message = self.apply_hide_option(bool(self.hide_var.get()))

        language_message = self.apply_fix_option(bool(self.fix_var.get()))

        extract_message = self.apply_extract_options()

        scan_message = self.start_scan()

        details = [
            "Shared folders saved successfully.",
            port_message,
            hide_message,
            language_message,
            extract_message,
            scan_message
        ]

        messagebox.showinfo(
            "Settings Saved",
            "\n\n".join(text for text in details if text)
        )


def main():

    root = tk.Tk()
    SharedFoldersApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
