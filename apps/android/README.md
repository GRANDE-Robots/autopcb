# AutoPCB for Android

## Overview

A phone cannot run KiCad, so this app is a thin shell that controls `autopcb serve` running on your computer. It pairs with the server once, keeps the pairing in encrypted storage, and shows the server's web page in a WebView that cannot leave the paired address. Plain Android Views, Kotlin, no Jetpack Compose. Application id `org.granderobots.autopcb`, minSdk 26, compileSdk and targetSdk 35, Java 17.

## Pairing

1. On the computer run `autopcb serve --host ADDRESS`, where `ADDRESS` is the LAN or Tailscale address the phone can reach. In a terminal the server prints a link `https://HOST:PORT/#token=TOKEN&pin=SHA256` and draws it as a QR code. Without the server's `phone` extra the link is `http://HOST:PORT/#token=TOKEN`.
2. In the app tap Scan QR code, or paste the link into the text field and tap Pair.
3. The app calls `/api/info` with the token. Only an AutoPCB API level 1 server that accepts the token is stored; every other answer shows a message (cannot reach the computer, different certificate, not a supported AutoPCB server, token rejected).

The main screen checks the server whenever the app comes to the front. A lost connection or a rejected token then covers the page with a message, Retry (lost connection only) and Pair again. While the app stays in front, the page itself tells that the computer is out of reach and recovers. A rejected token means the computer's token was replaced with `autopcb serve --new-token`; the app keeps the old pairing until a new link is accepted. The menu item Forget this computer asks first, because the phone alone cannot pair again, then deletes the pairing and returns to the pair screen. Back closes what the page has on top, then returns to the place it showed before, and then leaves the app; while a message covers the page, Back leaves at once. Messages are announced to a screen reader, and both screens scroll when large text does not fit. About and licenses, also in the menu of the pair screen, shows the copyright, the licenses and where the source code is.

## Build and test

Needs JDK 17 or newer and the Android SDK (`ANDROID_HOME`, platform `android-35`, build-tools `35.0.0`). Run in this folder:

```
./gradlew assembleDebug testDebugUnitTest
./gradlew assembleDebugAndroidTest
./gradlew connectedDebugAndroidTest
```

The first two build the debug APK (`app/build/outputs/apk/debug/app-debug.apk`), run the JVM unit tests (link parser, origin check, certificate pin, `/api/info` classifier) and compile the instrumented tests. The third runs the instrumented tests and needs an emulator:

- `LanguageTest` checks that the phone's language list chooses the texts, also after a web view has added its own languages to the app's.
- `AboutTest` opens the licenses from the menu of both screens and goes back.
- `PairFlowTest` pairs over HTTP with an in-process fake server on 127.0.0.1, and forgets the computer after a No and a Yes.
- `BackTest` opens a dialog in the page, as an enlarged board is one. The dialog stays when the phone turns. Back closes it, and the next press leaves the app. It also adds a place to the page's history, which the first press goes back from, unless the computer is out of reach and the message covers the page.
- `RendererTest` kills the process that renders the page, as Android does when memory runs out, and expects the page back.
- `TlsPairFlowTest` pairs over HTTPS with two real `autopcb serve` servers on the computer that runs the emulator. Start them with `bash ../pairing_servers.sh FOLDER` and pass four of the printed values as `-Pandroid.testInstrumentationRunnerArguments.autopcbPortA=...`, `autopcbTokenA`, `autopcbPinA` and `autopcbPortB`. Add `-Pandroid.testInstrumentationRunnerArguments.class=org.granderobots.autopcb.PairFlowTest` to run only the tests that need no server.

They run only in CI (`.github/workflows/android.yml`, API 34 emulator); they have not been run on a developer machine or a real phone. The [phone test](../../docs/phone-test.md) lists what to try on one.

The emulator image has no Google Play services. Where they are present, the WebView loads fonts from them for a few seconds after it starts, and Android closes the app if they restart in that time, as they do about a minute after a new device's first boot. The same could happen on a phone if Play services restart at that moment, but this has not been tried. The app cannot prevent it, and it keeps the pairing.

The version comes from `pyproject.toml`. `./gradlew assembleRelease` builds the APK of a release, signed when `AUTOPCB_KEYSTORE` names the keystore and `AUTOPCB_KEYSTORE_PASSWORD` holds its password, and unsigned without them. [Signing](../../packaging/README.md#signing) says how to make the key. The instrumented tests run on the debug build.

`app/licenses.txt` holds the copyright of AutoPCB, the address of its source code and the licenses of the libraries in the app. The build adds the GPL from the root `LICENSE` and puts both into the app as `assets/licenses.txt`. It stops when the app contains a library group that the file does not name; add the group and, for another license, its text. The address names the version, so it changes with `pyproject.toml`.

## Security notes

- The token, origin and certificate pin are stored with `EncryptedSharedPreferences` under a Keystore-backed master key. The token is never logged, never written to plain preferences, and `android:allowBackup` is off.
- The WebView loads `{origin}/#token=TOKEN`; the token travels in the URL fragment, so it never reaches a server log, and the page moves it into its own session storage.
- The WebView refuses, without opening a browser, every navigation whose scheme, host or port differs from the paired origin. File and content access and remote debugging are off.
- An https pairing trusts exactly one certificate: the one whose SHA-256 the link carries (`CertificatePin`). `/api/info` calls use a trust manager that accepts only that certificate and only the paired host. The network security config trusts no certificate authority, so every HTTPS connection the WebView makes fails system validation and reaches `OriginLockedClient`, which proceeds only for the paired origin presenting the pinned certificate; a certificate an authority vouches for gets no way around the pin. The page, and with it the token, loads only after the pinned `/api/info` check succeeds. A different certificate shows a warning instead of the page. `TlsPairFlowTest` checks this path on the emulator. Two parts of it are not exercised: a certificate that an authority vouches for, and the branch that reads the certificate on API 26 to 28.
- Cleartext: an `http://` link, from a server without the `phone` extra, is still accepted, so the network security config allows cleartext traffic. Over such a link the token and everything the page shows cross the network unencrypted; use it only over a network you trust, such as Tailscale.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`.gitignore`](.gitignore) | Keeps Gradle caches, build output and `local.properties` out of git. | None | git |
| [`app`](app) | The application module: sources, resources, manifest, unit and instrumented tests. | `build.gradle.kts`, Android SDK 35 | `settings.gradle.kts` |
| [`build.gradle.kts`](build.gradle.kts) | Pins the Android Gradle Plugin and Kotlin versions. | Gradle | `app` |
| [`gradle`](gradle) | The Gradle wrapper files that fix the Gradle version. | Network on first use | `gradlew`, `gradlew.bat` |
| [`gradle.properties`](gradle.properties) | Gradle memory, AndroidX and Kotlin style switches. | None | Gradle |
| [`gradlew`](gradlew) | Wrapper script for Linux and macOS. | `gradle`, JDK 17 or newer | Developers, `../../.github/workflows/android.yml` |
| [`gradlew.bat`](gradlew.bat) | Wrapper script for Windows. | `gradle`, JDK 17 or newer | Developers |
| [`settings.gradle.kts`](settings.gradle.kts) | Names the project, includes `app` and sets the repositories. | None | Gradle |
