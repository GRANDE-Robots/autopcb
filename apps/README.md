# apps

Native phone shells for AutoPCB. A phone cannot run KiCad, so each app pairs with `autopcb serve` on a computer that has it and shows that server's page in a view locked to the paired address. Pair by scanning the QR code that `autopcb serve` draws, or by pasting its link. CI tests both apps without a real phone; the [phone test](../docs/phone-test.md) is the part that a person does.

To change a text, edit `texts.json`, run `python scripts/run.py --project . apps texts`, and commit the string files it writes. Each phone shows the first of its languages that the app has, otherwise English. When a native speaker has reviewed a language, update its `review` entry.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`android/`](android/README.md) | The Android app in Kotlin and Gradle: pairing screen, token in encrypted storage, and a locked WebView with lost-connection and rejected-token states. | Android SDK 35, Gradle, `scripts/autopcb/serve.py` | `.github/workflows/android.yml` |
| [`ios/`](ios/README.md) | The iOS app in Swift and SwiftUI: the same flow with the token in the Keychain. Verified only in the CI simulator, because installing on a real iPhone needs an Apple Developer account. | Xcode on the runner, XcodeGen, `scripts/autopcb/serve.py` | `.github/workflows/ios.yml` |
| [`pairing_servers.sh`](pairing_servers.sh) | Starts two real `autopcb serve` TLS servers with different certificates, reads their pairing links from the private files they name, and prints their ports, token and fingerprints, so the app tests can pair over HTTPS. | Python with `cryptography`, `scripts/autopcb` | `.github/workflows/android.yml`, `.github/workflows/ios.yml` |
| [`texts.json`](texts.json) | Every text of both apps in English, Spanish, Hindi and Simplified Chinese. The last three are machine translations that no native speaker has reviewed. | None | `scripts/utils/app_texts.py`, which writes the Android and iOS string files from it |
