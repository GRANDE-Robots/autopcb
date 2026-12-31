# app

The Android application module: pairing, encrypted storage, the locked WebView, the licenses and their tests.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`build.gradle.kts`](build.gradle.kts) | Android and Kotlin build settings, SDK levels, dependencies, the version, the license text in the app and the signing of a release. | `../build.gradle.kts`, `licenses.txt`, `../../../LICENSE`, `../../../pyproject.toml` | Gradle |
| [`licenses.txt`](licenses.txt) | The copyright and the source code of AutoPCB, and the libraries in the app with their licenses. The build adds the GPL after it. | None | `build.gradle.kts`, `scripts/verification/test_cli.py` |
| [`src/`](src) | `main`: the app sources under `kotlin/org/granderobots/autopcb`, resources and manifest; the `strings.xml` files are generated from `../../texts.json`. `test`: JVM unit tests of the link parser, origin check, certificate pin and `/api/info` classifier. `androidTest`, run in CI only: `AboutTest` for the licenses, `BackTest` for the Back key on an enlarged board and on the page's places, `LanguageTest` for the choice of language, `PairFlowTest` against an in-process fake server, `RendererTest` for a page whose renderer dies and `TlsPairFlowTest` against two real `autopcb serve` servers. | AppCompat, security-crypto, zxing-android-embedded, JUnit, `org.json`, AndroidX Test, Espresso, `../../pairing_servers.sh` | `build.gradle.kts`, `testDebugUnitTest`, `connectedDebugAndroidTest` |
