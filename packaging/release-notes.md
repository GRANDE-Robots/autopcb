Installers for Windows, Linux and macOS, and an Android APK. `SHA256SUMS` lists the checksum of every file.

**Install**

- Windows 10 or 11 (x64): install KiCad 10, then run the `.exe`. It installs per user. The installer is not signed; if Windows shows "Windows protected your PC", choose More info, then Run anyway.
- Linux (amd64, checked on Ubuntu 24.04): `sudo add-apt-repository ppa:kicad/kicad-10.0-releases && sudo apt update && sudo apt install ./autopcb_*_amd64.deb`. The package needs KiCad 10, which Ubuntu's own archive does not have.
- macOS 14.4 or later, which the bundled Qt needs (only macOS 15 was tried): install KiCad 10, then open the `.dmg` for your Mac, `arm64` for Apple silicon or `x86_64` for Intel, and drag AutoPCB to Applications. If macOS blocks the first start because the app is not notarized, allow it under System Settings, Privacy & Security, Open Anyway.
- Android: install the APK. On the computer run `autopcb serve --host ADDRESS`, with the computer's LAN or Tailscale address, and scan the QR code. Allow AutoPCB if the computer's firewall asks. On Windows and macOS, the [README](https://github.com/GRANDE-Robots/autopcb#installation) gives the program's path to use in place of `autopcb`. An APK named `-android-debug.apk` is a debug build: someone with debugging access to the phone can read what the app keeps, including the pairing. Its key changes with every build, so to update from or to one, remove the old app first and pair again.

**License**

AutoPCB is free software under the GNU General Public License, version 3 or later, with the additional permissions in the [README](https://github.com/GRANDE-Robots/autopcb#license), and comes without any warranty. Its source code is attached. The installers contain Qt and PySide6 6.12.1 under the GNU Lesser General Public License, version 3, with their source code at <https://download.qt.io/archive/qt/6.12/6.12.1/single/> and <https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/>. The licenses of all software in an installer are in its `licenses` folder, and those of the APK in its `licenses.txt`, which the app shows under "About and licenses".

**Routing**

- The two tracks of a differential pair are drawn side by side, with the pair width and gap of their net class or custom rule. AutoPCB does not calculate their impedance or make them equally long. The [README](https://github.com/GRANDE-Robots/autopcb#what-it-does-not-do) says which pairs it knows.
- The search follows KiCad's custom rules for track width, clearance, pair gap and the clearance of unplated holes. The other kinds are applied by KiCad's check, so connections near them can stay open.
- A gap that is exactly as wide as the clearance is enough, so tracks reach rows of pads at 0.4 mm pitch where the board's rules leave room for them.

**What was checked**

- Software: the full test suite, which includes the code-rules audit, passes in CI on Linux, macOS and Windows. `ruff format` and `ruff check` pass on Linux.
- Windows installer, Linux package and both macOS disk images: each was installed on a CI machine with KiCad 10, where the desktop window opened and both reference designs were routed with no open connection and passed KiCad's electrical and design rule checks. Their checked export stays blocked, as it should, because it needs a person's electrical review. On Windows and Linux the program was then removed.
- Desktop app: its tests ran in CI on Linux, Windows and both kinds of Mac.
- Android: unit tests, and pairing over HTTP and HTTPS and the choice of language on an emulator in CI.
- iOS: unit tests, and pairing over HTTPS and the choice of language on a simulator, pass in CI. No iOS build is attached, because installing on an iPhone needs an Apple Developer account.

**Not checked**

- A person working through a design of their own in the desktop app on Windows or macOS.
- The installers on a computer without developer tools, or as a user downloads them, with the system's warnings. The Windows steps for that are in `packaging/check_windows_release.ps1`.
- The Android app, and the page in Safari, on a real phone. [`docs/phone-test.md`](https://github.com/GRANDE-Robots/autopcb/blob/master/docs/phone-test.md) is a test for it.
- The Spanish, Hindi and Simplified Chinese texts of the phone page and apps are machine translations that no native speaker has reviewed.
- No hardware evidence. Bench bring-up of the reference boards is pending.
