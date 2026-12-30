# packaging

Builds and checks the desktop distribution of AutoPCB. Building needs Python 3.14, whose license text the bundle carries; python.org ships 3.14 with OpenSSL 3.5. On macOS, set `AUTOPCB_CODESIGN_IDENTITY` to a signing identity to sign the app and the disk image; without it the app gets an ad-hoc signature, which names nobody, and the image none.

`build_desktop.py` runs PyInstaller with `autopcb.spec`, collects the license texts with `third_party.py`, and wraps the program folder in the installer of the system it runs on. `check_installed.py` then checks the installed program the same way on every system.

## Signing

The Release workflow signs what it has the secrets for and builds the rest as before. Add them in GitHub under Settings > Secrets and variables > Actions > New repository secret. No other workflow uses them.

### Android

Android installs an update only when it has the same key as the app on the phone. If the key is lost, every user must remove the app, install it again and pair again, so keep the file and its password in two safe places outside GitHub.

1. Make the key once, on your own computer, with the `keytool` of any JDK. It asks for a new password:

   ```bash
   keytool -genkeypair -storetype PKCS12 -keystore autopcb.keystore -alias autopcb -keyalg RSA -keysize 4096 -validity 10000 -dname "CN=GRANDE Robots"
   ```

2. Add the secret `ANDROID_KEYSTORE` with the text that `base64 < autopcb.keystore` prints, on Windows in Git Bash, and `ANDROID_KEYSTORE_PASSWORD` with the password.
3. Start the Release workflow. The draft then has `AutoPCB-<version>-android.apk` in place of the `-android-debug.apk`. Compare the certificate's SHA-256 digest in the log of the Android build with the one that `keytool -list -keystore autopcb.keystore` prints; `keytool` writes it in capitals with colons.
4. From 2027 Google plans to let phones everywhere install only apps of a [verified developer](https://developer.android.com/developer-verification), also from outside its store, unless the user has unlocked other apps, which takes a day. Register `org.granderobots.autopcb` with that digest in the [Android Developer Console](https://developer.android.com/developer-verification/guides/android-developer-console), 25 USD. Do it soon: when 50 phones have the app, Google also asks for an APK that is signed with the key and holds a text from the console.

### macOS

macOS blocks a downloaded app until Apple has checked it, which Apple calls notarizing, and Apple checks only apps signed with a Developer ID certificate.

1. Join the [Apple Developer Program](https://developer.apple.com/programs/enroll/), 99 USD a year. Users see the name of the member: GRANDE Robots for an organization, which must be a legal entity with a D-U-N-S number and a website of its own, or your legal name for a person.
2. Make a [Developer ID Application certificate](https://developer.apple.com/help/account/certificates/create-developer-id-certificates/), which only the account holder can do. Open it on the Mac that made the request, then export it with its private key from Keychain Access as a `.p12` file with a password.
3. In App Store Connect, under Users and Access > Integrations > App Store Connect API > Team Keys, make a key with the access Developer. Its `.p8` file can be downloaded only once.
4. Add these secrets:

   | Secret | Value |
   | --- | --- |
   | `MACOS_CERTIFICATE` | What `base64 < certificate.p12` prints |
   | `MACOS_CERTIFICATE_PASSWORD` | The password of the `.p12` file |
   | `MACOS_NOTARY_KEY` | The text of the `.p8` file |
   | `MACOS_NOTARY_KEY_ID` | The ID of that key |
   | `MACOS_NOTARY_ISSUER` | The issuer ID shown above the team keys |

5. Start the Release workflow. In both macOS builds, the step "Notarize the disk image" must show the status `Accepted`, and "Check disk image" the line `source=Notarized Developer ID`. Apple can [hold the first submission](https://developer.apple.com/forums/thread/840373) of a new account for days. The macOS builds then stop after two hours and the draft stays as it was. Start the workflow again later, or remove `MACOS_NOTARY_KEY` to release an app that is signed but not notarized.

The signing steps ran once without Apple's certificate, on 29 December 2026 in the Installers workflow, on an Apple silicon and an Intel Mac. With a self-made certificate, all 78 programs and libraries carried the signature, a timestamp and the hardened runtime, which Apple requires, and the app opened and routed both reference designs. That trial needed the entitlement `com.apple.security.cs.disable-library-validation`, because a self-made certificate has no Team ID that shows the app and its libraries belong together. A Developer ID certificate has one, so the builder leaves the entitlement out. Not tried: a Developer ID certificate, notarizing, and the first start of a downloaded copy.

### Windows

The installer is not signed, and no workflow step signs it yet. A signature makes Windows name the publisher. It does not end the warning at once: that goes away when enough people have installed AutoPCB.

[SignPath Foundation](https://signpath.org/terms) signs open-source programs free of charge and suits AutoPCB best. Windows then names SignPath Foundation as the publisher.

1. Publish a release first, because they take only programs that are already released.
2. Turn on two-factor authentication for everyone who can change the repository, and add the section "Code signing policy" that their terms describe to the root README and the release notes.
3. [Apply](https://signpath.org/apply). Once they accept, a signing step can go into `installers.yml`. A person approves each signing.

To be named as the publisher yourself, or to sell AutoPCB under a second license, which their terms rule out, use [Azure Artifact Signing](https://learn.microsoft.com/azure/artifact-signing/quickstart) instead. It costs 9.99 USD a month (November 2026), for organizations in the US, Canada, the EU, the UK and some other countries, and for persons in the US and Canada.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`app_icon.py`](app_icon.py) | Renders the application icon into the icon file of Windows (`.ico`) or macOS (`.icns`). | PySide6, `scripts/autopcb/autopcb.svg` | `build_desktop.py`, `scripts/verification/test_build_desktop.py` |
| [`autopcb.spec`](autopcb.spec) | What PyInstaller bundles: the command-line program, the program without a console on Windows, the data files and the engine's sources without their tests. On Linux it leaves out the system libraries. | PyInstaller, `hooks/` | `build_desktop.py` |
| [`build_desktop.py`](build_desktop.py) | Builds the bundle, then a platform installer on the host system: Inno Setup on Windows, a disk image on macOS and a Debian package on Linux. On Windows, the installer and the programs name GRANDE Robots and the version of `pyproject.toml`, and Windows knows the app as `org.granderobots.autopcb`, the ID of the Android and macOS apps. The macOS app declares its version and macOS 14.4, the oldest that the bundled Qt is built for, so an older Mac says so before it starts the app. Signs every program and library in the macOS app, then the app and the image. The Debian package depends on KiCad 10 and on the system libraries that `dpkg-shlibdeps` finds the bundle needs. | `app_icon.py`, `autopcb.spec`, `third_party.py`, PyInstaller, Inno Setup 6 on Windows, `codesign` on macOS, `dpkg-dev` on Linux | `.github/workflows/installers.yml`, manual builds, `scripts/verification/test_build_desktop.py` |
| [`check_installed.py`](check_installed.py) | Checks an installed program. `start` checks the help, the license texts, `doctor` and that the desktop window opens, and saves a screenshot. `qualify` runs both reference projects, checks their boards and draft packages, and starts an edit campaign. | An installed AutoPCB, KiCad 10, a display, ImageMagick on Linux | `check_linux_release.sh`, `.github/workflows/installers.yml` |
| [`check_linux_release.sh`](check_linux_release.sh) | Three-phase check of the Debian package on an Ubuntu system with KiCad 10: `install` checks the files, the desktop entry and the start, `qualify` runs both reference projects, `remove` checks that nothing is left. | A built `.deb`, `check_installed.py` | `.github/workflows/installers.yml`, manual qualification |
| [`check_windows_release.ps1`](check_windows_release.ps1) | Two-phase check of the Windows installer on a clean Windows 11 x64 VM. Phase Install checks setup, the Start menu entry and the missing-KiCad diagnostic. Phase Qualify, after installing KiCad 10, runs both reference projects from the installed executable, guides a person through the desktop and checks uninstall. | A built installer, KiCad 10 | Manual qualification on a VM |
| [`hooks/`](hooks/README.md) | PyInstaller hooks of AutoPCB. | PyInstaller | `autopcb.spec` |
| [`licenses/`](licenses/README.md) | License texts of Python, Qt and the parts inside them, of parts of `cffi` and `cryptography`, and of the Microsoft runtime. | None | `third_party.py` |
| [`release-notes.md`](release-notes.md) | The text of the GitHub release: what is attached, how to install it, the license and the source code of Qt, what was checked and what was not. | `pyproject.toml` for the version of Qt | `.github/workflows/release.yml`, `scripts/verification/test_build_desktop.py` |
| [`third_party.py`](third_party.py) | Finds the owner of every bundled file and writes the `licenses` folder of the bundle, whose `README.txt` lists each part with its version, its license and the address of its source code. Stops the build at a file of unknown origin or a package without a license text. | `LICENSE` in the root, `licenses/`, PyInstaller's work folder | `build_desktop.py`, `scripts/verification/test_build_desktop.py` |
