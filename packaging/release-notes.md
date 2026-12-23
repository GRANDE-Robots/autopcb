Installers for Windows, Linux and macOS, and a debug-signed Android APK. `SHA256SUMS` lists the checksum of every file.

**Install**

- Windows (x64): install KiCad 10, then run the `.exe`. It installs per user.
- Linux (amd64, checked on Ubuntu 24.04): `sudo add-apt-repository ppa:kicad/kicad-10.0-releases && sudo apt update && sudo apt install ./autopcb_*_amd64.deb`. The package needs KiCad 10, which Ubuntu's own archive does not have.
- macOS: install KiCad 10, then open the `.dmg` and drag AutoPCB to Applications.
- Android: install the APK, then pair it with `autopcb serve` on the computer. It is signed with a debug key, so it is for sideloading, not a store.

**What was checked**

- Software: the full test suite, the code-rules audit, `ruff format` and `ruff check` pass in CI on Linux, macOS and Windows.
- Linux package: installed, qualified on both reference designs and removed on a clean runner.
- Desktop app: its tests ran in CI on Linux.
- Android: unit tests, and pairing over HTTP and HTTPS and the choice of language on an emulator in CI.
- iOS: unit tests, and pairing over HTTPS and the choice of language on a simulator, pass in CI. No iOS build is attached, because installing on an iPhone needs an Apple Developer account.

**Not checked**

- The Windows installer and the macOS disk image were built but not installed and qualified on a clean machine. The Windows check is manual: `packaging/check_windows_release.ps1`.
- The desktop app on Windows and macOS, beyond starting its command line on macOS during the build.
- The Spanish, Hindi and Simplified Chinese texts of the phone page and apps are machine translations that no native speaker has reviewed.
- The builds are not code-signed, so Windows and macOS will warn on first run.
- No hardware evidence. Bench bring-up of the reference boards is pending.
