# packaging

Builds and checks the desktop distribution of AutoPCB. Building needs Python 3.12, whose license text the bundle carries. On macOS, set `AUTOPCB_CODESIGN_IDENTITY` to a signing identity to sign the app; without it the app gets an ad-hoc signature, which names nobody.

`build_desktop.py` runs PyInstaller with `autopcb.spec`, collects the license texts with `third_party.py`, and wraps the program folder in the installer of the system it runs on. `check_installed.py` then checks the installed program the same way on every system.

## Signing

The Release workflow signs what it has the secrets for and builds the rest as before. Add them in GitHub under Settings > Secrets and variables > Actions > New repository secret. Pull requests and the other workflows never receive them.

### Android

Android installs an update only when it has the same key as the app on the phone. If the key is lost, every user must remove the app, install it again and pair again, so keep the file and its password in two safe places outside GitHub.

1. Make the key once, on your own computer, with the `keytool` of any JDK. It asks for a new password:

   ```bash
   keytool -genkeypair -storetype PKCS12 -keystore autopcb.keystore -alias autopcb -keyalg RSA -keysize 4096 -validity 10000 -dname "CN=GRANDE Robots"
   ```

2. Add the secret `ANDROID_KEYSTORE` with the text that `base64 < autopcb.keystore` prints, and `ANDROID_KEYSTORE_PASSWORD` with the password.
3. Start the Release workflow. The draft then has `AutoPCB-<version>-android.apk` in place of the `-android-debug.apk`. Compare the certificate's SHA-256 digest in the log of the Android build with the one that `keytool -list -keystore autopcb.keystore` prints.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`app_icon.py`](app_icon.py) | Renders the application icon into the icon file of Windows (`.ico`) or macOS (`.icns`). | PySide6, `scripts/autopcb/autopcb.svg` | `build_desktop.py`, `scripts/verification/test_build_desktop.py` |
| [`autopcb.spec`](autopcb.spec) | What PyInstaller bundles: the command-line program, the program without a console on Windows, the data files and the engine's sources without their tests. On Linux it leaves out the system libraries. | PyInstaller, `hooks/` | `build_desktop.py` |
| [`build_desktop.py`](build_desktop.py) | Builds the bundle, then a platform installer on the host system: Inno Setup on Windows, a disk image on macOS and a Debian package on Linux. The Debian package depends on KiCad 10 and on the system libraries that `dpkg-shlibdeps` finds the bundle needs. | `app_icon.py`, `autopcb.spec`, `third_party.py`, PyInstaller, Inno Setup 6 on Windows, `dpkg-dev` on Linux | `.github/workflows/installers.yml`, manual builds, `scripts/verification/test_build_desktop.py` |
| [`check_installed.py`](check_installed.py) | Checks an installed program. `start` checks the help, the license texts, `doctor` and that the desktop window opens, and saves a screenshot. `qualify` runs both reference projects, checks their boards and draft packages, and starts an edit campaign. | An installed AutoPCB, KiCad 10, a display, ImageMagick on Linux | `check_linux_release.sh`, `.github/workflows/installers.yml` |
| [`check_linux_release.sh`](check_linux_release.sh) | Three-phase check of the Debian package on an Ubuntu system with KiCad 10: `install` checks the files, the desktop entry and the start, `qualify` runs both reference projects, `remove` checks that nothing is left. | A built `.deb`, `check_installed.py` | `.github/workflows/installers.yml`, manual qualification |
| [`check_windows_release.ps1`](check_windows_release.ps1) | Two-phase check of the Windows installer on a clean Windows 11 x64 VM. Phase Install checks setup, the Start menu entry and the missing-KiCad diagnostic. Phase Qualify, after installing KiCad 10, runs both reference projects from the installed executable, guides a person through the desktop and checks uninstall. | A built installer, KiCad 10 | Manual qualification on a VM |
| [`hooks/`](hooks/README.md) | PyInstaller hooks of AutoPCB. | PyInstaller | `autopcb.spec` |
| [`licenses/`](licenses/README.md) | License texts of Python, Qt and the parts inside them, and of the Microsoft runtime. | None | `third_party.py` |
| [`release-notes.md`](release-notes.md) | The text of the GitHub release: what is attached, how to install it, what was checked and what was not. | None | `.github/workflows/release.yml`, `scripts/verification/test_build_desktop.py` |
| [`third_party.py`](third_party.py) | Finds the owner of every bundled file and writes the `licenses` folder of the bundle. Stops the build at a file of unknown origin or a package without a license text. | `LICENSE` in the root, `licenses/`, PyInstaller's work folder | `build_desktop.py`, `scripts/verification/test_build_desktop.py` |
