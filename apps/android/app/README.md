# app

The Android application module: pairing, encrypted storage, the locked WebView and their tests.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`build.gradle.kts`](build.gradle.kts) | Android and Kotlin build settings, SDK levels, dependencies, the version and the signing of a release. | `../build.gradle.kts`, `../../../pyproject.toml` | Gradle |
| [`src/`](src) | `main`: the app sources under `kotlin/org/granderobots/autopcb`, resources and manifest; the `strings.xml` files are generated from `../../texts.json`. `test`: JVM unit tests of the link parser, origin check, certificate pin and `/api/info` classifier. `androidTest`, run in CI only: `BackTest` for the Back key on an enlarged board, `LanguageTest` for the choice of language, `PairFlowTest` against an in-process fake server, `RendererTest` for a page whose renderer dies and `TlsPairFlowTest` against two real `autopcb serve` servers. | AppCompat, security-crypto, zxing-android-embedded, JUnit, `org.json`, AndroidX Test, Espresso, `../../pairing_servers.sh` | `build.gradle.kts`, `testDebugUnitTest`, `connectedDebugAndroidTest` |
