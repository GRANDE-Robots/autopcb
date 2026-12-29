/*
 * app/build.gradle.kts: builds the AutoPCB Android application and its tests. The version
 * is the one in pyproject.toml. The app's assets/licenses.txt is licenses.txt and, after
 * it, the GPL from the root LICENSE. A release APK is signed when the environment names the
 * keystore, AUTOPCB_KEYSTORE, and its password, AUTOPCB_KEYSTORE_PASSWORD.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

import org.gradle.api.artifacts.component.ModuleComponentIdentifier
import org.gradle.api.artifacts.result.ResolvedDependencyResult
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val (version, major, minor, patch) =
    Regex("""^version = "((\d+)\.(\d+)\.(\d+).*)"""", RegexOption.MULTILINE)
        .find(rootDir.resolve("../../pyproject.toml").readText())!!.destructured
val keystore: String? = System.getenv("AUTOPCB_KEYSTORE")

android {
    namespace = "org.granderobots.autopcb"
    compileSdk = 35

    defaultConfig {
        applicationId = "org.granderobots.autopcb"
        minSdk = 26
        targetSdk = 35
        versionCode = major.toInt() * 1_000_000 + minor.toInt() * 1_000 + patch.toInt()
        versionName = version
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    if (keystore != null) {
        val release = signingConfigs.create("release") {
            storeFile = file(keystore)
            storePassword = System.getenv("AUTOPCB_KEYSTORE_PASSWORD")
            keyAlias = "autopcb"
            keyPassword = storePassword
        }
        buildTypes.named("release") { signingConfig = release }
    }

    androidResources {
        localeFilters += listOf("en", "es", "hi", "b+zh+Hans", "zh-rCN")
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

dependencies {
    implementation("androidx.appcompat:appcompat:1.7.1")
    implementation("androidx.security:security-crypto:1.1.0")
    implementation("com.journeyapps:zxing-android-embedded:4.3.0")

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20250517")

    androidTestImplementation("androidx.test.ext:junit:1.3.0")
    androidTestImplementation("androidx.test:runner:1.7.0")
    androidTestImplementation("androidx.test.espresso:espresso-core:3.7.0")
}

/** Writes `licenses.txt`, all of [texts] in their order, to a folder of assets. */
abstract class LicenseText : DefaultTask() {
    @get:InputFiles
    @get:PathSensitive(PathSensitivity.NONE)
    abstract val texts: ConfigurableFileCollection

    @get:OutputDirectory
    abstract val assets: DirectoryProperty

    /** Joins the texts. */
    @TaskAction
    fun write() = assets.file("licenses.txt").get().asFile.writeText(texts.joinToString("") { it.readText() })
}

val writeLicenses by tasks.registering(LicenseText::class) {
    texts.from("licenses.txt", rootDir.resolve("../../LICENSE"))
}

androidComponents.onVariants { variant ->
    variant.sources.assets?.addGeneratedSourceDirectory(writeLicenses, LicenseText::assets)
}

val checkLicenses by tasks.registering {
    description = "Fails when the app contains a library that licenses.txt does not name."
    val notices = layout.projectDirectory.file("licenses.txt")
    val libraries = configurations.named("releaseRuntimeClasspath").flatMap { classpath ->
        classpath.incoming.resolutionResult.rootComponent.map { root ->
            val found = mutableSetOf<ModuleComponentIdentifier>()
            val pending = ArrayDeque(listOf(root))
            while (pending.isNotEmpty()) {
                pending.removeFirst().dependencies
                    .filterIsInstance<ResolvedDependencyResult>()
                    .forEach { dependency ->
                        val id = dependency.selected.id
                        if (id is ModuleComponentIdentifier && found.add(id)) {
                            pending.add(dependency.selected)
                        }
                    }
            }
            found.map { it.group }.toSortedSet()
        }
    }
    inputs.file(notices)
    inputs.property("libraries", libraries)
    doLast {
        val named = notices.asFile.readLines().map { it.substringBefore(": ") }
        val missing = libraries.get().filter { group ->
            named.none { group == it || group.startsWith("$it.") }
        }
        check(missing.isEmpty()) { "licenses.txt does not name $missing" }
    }
}

tasks.named("preBuild") { dependsOn(checkLicenses) }
