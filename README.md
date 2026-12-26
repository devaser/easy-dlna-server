
# Easy DLNA Server

A lightweight DLNA/UPnP media server originally built for Windows and ported to Linux and macOS. It is optimized for modern Samsung Tizen TVs, though it should work with any standard DLNA client. It runs as a background service (Windows service), shares your selected folders with devices on your local network (TVs, game consoles, media players), and includes a system tray app (Windows) and a menu bar app (macOS) for easy control.
There is no transcoding yet. It can fix the subtitles of your videos for the TVs: external SRT subtitles, hiding image subtitles, fixing language names and extracting the subtitles of your videos to SRT files (see [Subtitles](#subtitles)).

Roadmap / Planned Features

• Audio Transcoding: Add transcoding support, primarily for DTS and TrueHD audio tracks not natively supported by Samsung TVs.

• PGS to SRT: Extract the image subtitles (PGS) and convert them to text subtitles with OCR, either when a video has only PGS subtitles or always.


## Components

| Executable | What it does |
|---|---|
| `EasyDLNAService.exe` | The Windows service: SSDP discovery (UDP 1900) and the HTTP media server (TCP 8200 by default, configurable). |
| `EasyDLNATray.exe` | System tray app: start/stop the service, scan the library, open settings, open the service log. |
| `EasyDLNASettings.exe` | Settings window (shared folders, HTTP port and subtitle options). |
| `EasyDLNAScanner.exe` | Scans the shared folders and updates the media library. |

On macOS, `Easy DLNA Server.app` holds the menu bar app and the Settings window, and the `easydlna` command is the server.

## Install

1. Download `EasyDLNASetup.exe` from the [Releases](https://github.com/devaser/easy-dlna-server/releases) page.
2. Run it as administrator.
3. Leave **Allow Easy DLNA Server through Windows Firewall** selected so other devices on your network can find the server. This creates two inbound rules, only for the Easy DLNA service:
   - UDP 1900 (SSDP discovery)
   - TCP 8200 (HTTP, the default port; it can be changed in Settings)

   Both rules accept connections from the local subnet only, on the Private, Domain and Public profiles.

To install silently and skip the firewall rules:

```
EasyDLNASetup.exe /VERYSILENT /TASKS="!firewall"
```

Uninstalling removes the service, the firewall rules and the program files. The data stored in `%ProgramData%` is not touched.

## Install on Linux (Ubuntu and Debian)

1. Download `easydlna_<version>_<architecture>.deb` from the Releases page.
2. Install it:

   ```
   sudo apt install ./easydlna_*.deb
   ```

3. Choose how to run it:

   ```
   easydlna setup
   ```

   - **User service:** runs as you, starts when you log in. The simplest choice on a desktop. To keep it running after you log out, run `loginctl enable-linger $USER`.
   - **System service:** runs as the `easydlna` user and starts at boot. Commands that change anything need `sudo`. The user `easydlna` must be able to read your media folders.

   `setup` can also open the ports in `ufw` (UDP 1900 and the HTTP port, local network only).

4. Add your folders and start sharing:

   ```
   easydlna folders add ~/Videos
   easydlna status
   ```

#### System service and media folders

The system service runs as the `easydlna` user, so it must be able to read your media folders. A folder outside your home, such as `/srv/media`, works directly if everybody can read it. A folder in your home usually does not, because your home is private. Give the service access without opening the folder to everybody (this needs the `acl` package):

```
sudo apt install acl
sudo setfacl -m u:easydlna:x /home/YOUR_USER
sudo setfacl -R -m u:easydlna:rX /home/YOUR_USER/Videos
sudo easydlna folders add /home/YOUR_USER/Videos
```

`easydlna folders add` prints these commands for you when access is denied. With the user service none of this is needed, because it runs as you.

#### Keeping the computer awake

While a video is playing, Easy DLNA Server keeps the computer from going to sleep (you can see it with `systemd-inhibit --list`). It stays awake for 5 minutes after the last video ends.

- **User service:** the program asks the system for a sleep lock itself.
- **System service:** the `easydlna` user has no login session, and the system does not give it a sleep lock ("Access denied"). So `easydlna install-service --system` also installs two small helper units, `easydlna-awake.path` and `easydlna-awake.service`. The service creates the file `/run/easydlna/streaming` while it streams, and the helper, which runs as root, holds the sleep lock for as long as that file exists. `easydlna uninstall-service` removes them.

Other commands: `start`, `stop`, `restart`, `logs -f`, `scan`, `folders list|remove`, `port [NUMBER]`, `firewall open|close` and `uninstall-service`. Run `easydlna --help` for the details.

The HTTP port is 8200 by default. Change it with `easydlna port NUMBER`; the service restarts and the `ufw` rules are updated when you run the command as root.

To remove the package: `sudo apt remove easydlna` (or `purge` to also delete the data of the system service).

## Install on macOS (experimental)

1. Download `easydlna-<version>-<architecture>.pkg` and open it. The package is not signed, so macOS asks you to confirm it (right-click the package, then Open).
2. Open **Easy DLNA Server** from Applications. It has no window: it puts an icon in the menu bar, and the first time it installs and starts the service for you.
3. Add your shared folders from the **Settings** item of the menu.

The menu bar icon has the same menu as the Windows tray: the state of the service, start and stop, scan the library, Settings (shared folders, HTTP port and subtitle options), the service log and Quit. Settings saves the folders, scans the library and restarts the server if you change the port. It starts the server if it was stopped.

To have the menu bar icon at login, add **Easy DLNA Server** in System Settings, General, Login Items.

macOS supports the user service only. The first time, the macOS firewall asks for permission: choose Allow. When the server first reads a folder such as Movies, macOS also asks for access to it: choose Allow. If you changed the folders and the question did not appear, restart the service with `easydlna restart`.

You can also manage everything from Terminal: `easydlna folders add ~/Movies`, `easydlna status`, `easydlna logs -f` and the other commands listed in the Linux section.

## Subtitles

### External .srt files

Easy DLNA Server looks for `.srt` files next to each video, with the same name:

```
Movie.mkv
Movie.srt          (no language, listed first)
Movie.en.srt
Movie.es.srt
Movie.pt-BR.srt
```

- **Samsung TVs** can use only one external subtitle, so they get the first one: the file without a language, or else the first by name. They do not show the language that is in the name of the file.
- **LG (webOS) and other standard DLNA clients** get every subtitle. The language is part of the subtitle URL (for example `es.srt`), but most TVs do not show it, so the tracks usually appear as "Subtitle 1, 2, 3". Results vary by TV model.

### Subtitle options

The **Subtitles** tab of Settings has options for the subtitles that are inside the video files. None of them modifies your videos: the changes are made to the data that is sent to the TV, or go to separate files.

**Hide image subtitles (PGS) in MKV files** (off by default). Image subtitles (PGS) are not normally compatible with TVs. When an MKV file has them, Samsung TVs do not announce the language of its text subtitles, and a Samsung TV lists at most 30 subtitle tracks. With this option on, the image subtitle tracks are hidden from the TV as the file is sent (a few bytes of its header change, and the size of the file does not), so the text subtitles show their language. Each MKV is analysed once in the background, and the first scan takes a little longer.

**Fix the language names of the tracks** (on by default). Some Samsung TVs do not know the language codes that many files use for some languages (for example Czech, Swedish or Turkish) and list those tracks as "Language 1", "Language 2"... With this option on, the server sends the two letter code that the TV understands. It applies to the audio and subtitle tracks of MKV files.

**Extract the text subtitles to external .srt files** (off by default). The text subtitles of your videos are saved as `.srt` files, and the server offers them to the TV as external subtitles. It reads SRT, ASS and SSA tracks (MKV) and mov_text tracks (MP4, M4V and MOV), without ffmpeg. Image subtitles are not extracted. External subtitles also sometimes have a better sync than the ones inside the video. It is done in the background after each scan, and only once for each video and set of options.

- **Extract from:** all the videos, or only MP4 and the other formats that are not MKV (Samsung TVs show the subtitles inside MKV files, but not the ones inside MP4 files).
- **Which subtitles:** only your preferred language (recommended for Samsung TVs, which read only one external subtitle), or all of them.
- **Preferred language:** the list has English first and then the languages in alphabetical order, with regional variants such as Spanish (Spain) or Portuguese (Brazil). A checkbox prefers the SDH version (for the hearing impaired).
- **If the video has no subtitle in that language:** extract its first subtitle, or nothing.
- **Save the subtitles:** in the data folder (default, it keeps your folders clean) or next to the video.
- **Remove the codes that TVs do not understand** (on by default): codes of position and style such as `{\an8}` and HTML tags other than bold, italic and underline.

The subtitle in the preferred language is saved without the language in its name (`Movie.srt`), because that is the one a Samsung TV reads. When you extract all the subtitles, the others are saved as `Movie.en.srt`, `Movie.fr.srt`... for the TVs that list them all, and the server announces the language of every one. A video that already has an `.srt` file of its own is left alone. The extracted files are removed when you change the options, when the video changes and when it leaves the library.

### Options without the Settings window

The options are saved in `config/settings.json` of the data folder, and the server reads them while it runs: there is no need to restart it. On Linux there is no Settings window, so edit that file:

| Setting | Values | Default |
|---|---|---|
| `http_port` | TCP port of the server (restart needed) | `8200` |
| `hide_image_subtitles` | `true`, `false` | `false` |
| `fix_language_codes` | `true`, `false` | `true` |
| `extract_subtitles` | `true`, `false` | `false` |
| `extract_only_non_mkv` | `true`, `false` | `false` |
| `extract_mode` | `"favorite"` (preferred language only), `"all"` | `"favorite"` |
| `favorite_language` | two letter code (`"es"`), with a region (`"es-ES"`) or `""` for the first subtitle | `""` |
| `favorite_sdh` | `true`, `false` | `false` |
| `extract_fallback` | `"first"`, `"none"` | `"first"` |
| `extract_location` | `"data"`, `"movie"` | `"data"` |
| `clean_subtitle_codes` | `true`, `false` | `true` |

The data folder is `%ProgramData%\Easy DLNA Server` on Windows, `~/Library/Application Support/Easy DLNA Server` on macOS (user service), `~/.local/share/easydlna` on Linux (user service) and `/var/lib/easydlna` on Linux (system service). The subtitles extracted to the data folder are in its `subtitles` folder.

## Shared folders

Add or remove shared folders in Settings (Windows and macOS) or with `easydlna folders` (Linux and macOS). The server notices the change by itself, without restarting, and lists the folders in its log.

## Troubleshooting

### Subtitle messages in the log

The service log shows what the subtitle options do. `[MKV]` lines are the analysis of the image subtitles and the changes to the header of a file while it is sent. `[SUBS]` lines are the extraction of subtitles: one line for each video that got subtitle files, and a warning when the database is busy (the scan and the server both write to it, so the work is tried again later). The messages of a scan started from the tray or from Settings are in `scan.log`.

### Log every HTTP request

If a TV does not behave as expected, turn on the HTTP debug log. It is off by default. When on, the server writes to its log every request it receives (path, `Range` and `User-Agent`), plus the library browsing exchange with the TV, which shows what the TV asks for and what it is sent. The log then contains the IP addresses of your devices and the titles of your videos, so review it before sharing it.

Set the variable `EASYDLNA_DEBUG_HTTP=1` and restart the service:

- **Windows service** (run PowerShell as administrator):

  ```
  New-ItemProperty -Path HKLM:\SYSTEM\CurrentControlSet\Services\EasyDLNAServer -Name Environment -PropertyType MultiString -Value "EASYDLNA_DEBUG_HTTP=1" -Force
  Restart-Service EasyDLNAServer
  ```

  To turn it off, run `Remove-ItemProperty -Path HKLM:\SYSTEM\CurrentControlSet\Services\EasyDLNAServer -Name Environment` and restart the service.
  The log is `%ProgramData%\Easy DLNA Server\logs\service.log` (you can also open it from the tray menu).

- **Linux (systemd):** run `sudo systemctl edit easydlna` (or `systemctl --user edit easydlna` for the user service) and add:

  ```
  [Service]
  Environment=EASYDLNA_DEBUG_HTTP=1
  ```

  Then run `easydlna restart` and read the log with `easydlna logs -f`. Delete those lines to turn it off.

- **macOS, or any system in the foreground:** stop the service and run the server in a terminal:

  ```
  easydlna stop
  EASYDLNA_DEBUG_HTTP=1 easydlna run
  ```

  Press Ctrl+C when you are done. From source on Windows, use `set EASYDLNA_DEBUG_HTTP=1` before `py -3.13 main.py`.

## Build from source

Requirements: Windows and Python 3.13.

```
py -3.13 -m pip install -r requirements-dev.txt
```

Run the tray app and the Settings window from source:

```
py -3.13 tray.py
py -3.13 settings_window.py
```

Build the executables (one `.spec` file per executable) and the installer:

```
py -3.13 -m PyInstaller EasyDLNAService.spec
py -3.13 -m PyInstaller EasyDLNATray.spec
py -3.13 -m PyInstaller EasyDLNAScanner.spec
py -3.13 -m PyInstaller EasyDLNASettings.spec
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" EasyDLNASetup.iss
```

### Linux and macOS packages

The packages are built with PyInstaller on the system they are meant for (a package cannot be built for another system or processor).

```
# Ubuntu or Debian (use the oldest Ubuntu you want to support, for example 22.04)
sudo apt install python3 python3-venv
bash packaging/linux/build-deb.sh          # creates dist/easydlna_<version>_<architecture>.deb

# macOS (builds the server and Easy DLNA Server.app)
bash packaging/macos/build-pkg.sh          # creates dist/easydlna-<version>-<architecture>.pkg
```

To run from source on Linux or macOS: `python3 -m venv .venv`, `.venv/bin/pip install -r requirements.txt` and `.venv/bin/python easydlna.py setup`. On macOS, the menu bar app from source is `.venv/bin/python menubar.py`.

### Windows installer

The installer is written for [Inno Setup](https://jrsoftware.org/isinfo.php) 6.3 or later. It needs the four executables in `dist\`, plus `LICENSE` and `THIRD_PARTY_NOTICES.md`.

### Releasing (maintainers)

GitHub Actions builds and tests every package. To make a release:

1. Raise the version in `app_version.py` and in `EasyDLNASetup.iss` (`MyAppVersion`). The workflow stops if they differ from each other or from the tag.
2. Commit, then create and push the tag:

   ```
   git tag v0.5.0
   git push origin main v0.5.0
   ```

3. The **Release** workflow builds the Windows installer, the `.deb` packages for amd64 and arm64, and the macOS `.pkg` packages for Apple silicon and Intel. It installs each package and checks that the server answers (on macOS it also checks that the menu bar app is installed). If everything passes, it creates a **draft** release with the files and a `SHA256SUMS.txt`. Review it on GitHub and publish it.

The **CI** workflow checks every push and pull request: Python and shell syntax, matching versions, and that the server runs from source. The **Release** workflow can also be started by hand from the Actions tab to test the builds without making a release.

## License

Copyright (C) 2026 [devaser](https://github.com/devaser)



## ☕ Support

I build and maintain these tools in my free time for free. If this project saved you some time or you find it useful, consider buying me a coffee to help me cover a premium AI subscription so I can keep building and improving tools like this!

<a href="https://www.buymeacoffee.com/devaser" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee" style="height: 60px !important;width: 217px !important;" ></a>

Easy DLNA Server is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. See the [LICENSE](LICENSE) file for the full text.

Third-party components and their licenses are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
