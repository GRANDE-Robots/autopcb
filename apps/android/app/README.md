# app

The Android application module: pairing, encrypted storage, the locked WebView and their tests.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`build.gradle.kts`](build.gradle.kts) | Android and Kotlin build settings, SDK levels and dependencies. | `../build.gradle.kts` | Gradle |
| [`src/`](src) | `main`: the app sources under `kotlin/com/grande/autopcb`, resources and manifest. `test`: JVM unit tests of the link parser, origin check, certificate pin and `/api/info` classifier. `androidTest`, run in CI only: `PairFlowTest` against an in-process fake server and `TlsPairFlowTest` against two real `autopcb serve` servers. | AppCompat, security-crypto, zxing-android-embedded, JUnit, `org.json`, AndroidX Test, Espresso, `../../pairing_servers.sh` | `build.gradle.kts`, `testDebugUnitTest`, `connectedDebugAndroidTest` |
