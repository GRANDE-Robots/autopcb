# AutoPCB for iOS

A thin SwiftUI shell that controls `autopcb serve` running on your computer. A phone cannot run KiCad, so the app pairs with the server, keeps the pairing in the Keychain, and shows the server's web page in a locked web view.

**Build status.** The app is built and tested only in CI, on a simulator (`.github/workflows/ios.yml`).

## How to pair

1. On the computer, run `autopcb serve --host ADDRESS`, where ADDRESS is a LAN or Tailscale address of the computer.
2. The server prints a link of the form `https://HOST:PORT/#token=TOKEN&pin=SHA256` and draws it as a QR code. Without the server's `phone` extra the link is `http://HOST:PORT/#token=TOKEN`.
3. In the app, tap Scan QR code and point the camera at the code, or paste the link into the field and tap Pair.
4. The app calls `/api/info` with the token. Only a server that is AutoPCB, speaks API level 1 and accepts the token is stored.

The button with an "i" at the top of both screens shows the copyright, the license and where the source code is.

Messages: unreachable (any network error or a 5 second timeout), different certificate, not an AutoPCB server or unsupported API level, token rejected, or ready. VoiceOver reads each one.

When the computer cannot be used, a message with Pair again, and Retry for a lost connection, covers the page. Pair again opens the pair screen; the old pairing stays until a new link is accepted, and Cancel returns to it. Forget this computer asks first, because the phone alone cannot pair again.

## Build and test

Requires macOS with Xcode 16 or newer and [XcodeGen](https://github.com/yonaskolb/XcodeGen).

```sh
brew install xcodegen
cd apps/ios
xcodegen generate
xcodebuild test -project AutoPCB.xcodeproj -scheme AutoPCB \
  -destination 'platform=iOS Simulator,name=iPhone 16'
```

The TLS tests need two servers on the same Mac: start them with `bash ../pairing_servers.sh FOLDER` and export each value it prints with the prefix `TEST_RUNNER_`, for example `TEST_RUNNER_AUTOPCB_PORT_A`, before `xcodebuild test`.

The Xcode project is generated from `project.yml` and is not committed. The same steps run in `.github/workflows/ios.yml`, which picks the first available iPhone simulator.

Unit tests cover the link parser, the certificate pin and the `/api/info` classifier. `PairScreenUITests` checks the Scan, link and Pair controls, that the license opens, that `http://127.0.0.1:1/#token=x` shows the unreachable message, that a cancelled pairing keeps the computer of before, and that the phone's language list chooses the texts. `TlsPairingUITests` pairs over HTTPS with a real `autopcb serve` and waits for a project name that appears only after the page has used the token, then checks that a wrong pin, another server's certificate and a wrong token are refused with their own messages. It also answers No and then Yes to the question of Forget this computer. Each test first forgets a stored pairing.

## Security notes

- The token, origin and certificate pin are stored as one Keychain item (`kSecClassGenericPassword`, `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`). They are never written to UserDefaults or logged. The token is sent only in the `Authorization` header and in the URL fragment, which never reaches a server log.
- The web view is locked to the paired origin. Any navigation whose scheme, host or port differs is cancelled without a message, which also blocks `file:` URLs. The web view uses a non-persistent data store.
- Forget this computer deletes the Keychain item, and a new pairing replaces it. A rejected token means the computer's token was replaced with `autopcb serve --new-token`.
- An https pairing trusts exactly one certificate: the one whose SHA-256 the link carries (`CertificatePin`). The `/api/info` probe and the web view answer every TLS challenge through `PairingLink.answer`, which accepts only the paired host and port presenting that certificate. A different certificate is reported as untrusted and the page is not opened.
- An `http://` link, from a server without the `phone` extra, is still accepted. `Info.plist` sets `NSAllowsArbitraryLoads` to true for it because the exception for local networks does not cover Tailscale addresses (100.x.y.z or MagicDNS names), which iOS does not treat as local. Over such a link anyone who can see the traffic can read the token, so use it only over a network you trust.
- `NSLocalNetworkUsageDescription` explains the local network permission prompt; `NSCameraUsageDescription` explains the camera prompt.

## Limits

The app is verified only by the CI simulator run; there is no hardware evidence. The [phone test](../../docs/phone-test.md) covers the page in Safari on a real iPhone. Three behaviors are not exercised: the main-screen message for a stored token that stops working, with its way back from Pair again, a certificate refused only by the web view after the first check passed, and what VoiceOver reads. The simulator has no camera, so QR scanning is untested until a real device is used. Installing on a real iPhone needs an Apple Developer account to sign the app.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`Core/`](Core/) | Pure Swift logic with no UI or I/O: the pairing link parser, origin check, certificate pin and `/api/info` classifier. | Foundation, CryptoKit, Security | `Sources`, `Tests` |
| [`Resources/`](Resources/) | `Info.plist`, the asset catalog with the 1024 px app icon, the `.lproj` string tables generated from `../texts.json`, and `about.txt`, the copyright and the source code of AutoPCB. Its address names the version, so it changes with `pyproject.toml`. | `scripts/make_icon.py` for the icon, `scripts/utils/app_texts.py` for the tables | `project.yml`, `scripts/verification/test_cli.py` |
| [`Sources/`](Sources/) | The app: entry point, screens, license, Keychain store, server probe, web view and QR scanner. | `Core`, SwiftUI, WebKit, AVFoundation, Security | `project.yml` |
| [`Tests/`](Tests/) | XCTest unit tests for `Core`. | `Core`, XCTest | `project.yml` |
| [`UITests/`](UITests/) | XCUITest checks of the pair screen and of pairing over HTTPS. | The `AutoPCB` app, XCTest, `../pairing_servers.sh` | `project.yml` |
| [`scripts/`](scripts/) | `make_icon.py`, which redraws the app icon with Pillow: `python3 scripts/make_icon.py Resources/Assets.xcassets/AppIcon.appiconset/AppIcon.png`. | Pillow | Maintainers |
| [`project.yml`](project.yml) | XcodeGen definition of the app, unit-test and UI-test targets; `Core` is compiled into the app and the unit tests, and the root `LICENSE` is copied into the app. | XcodeGen, `../../LICENSE` | `.github/workflows/ios.yml` |
