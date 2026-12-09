/*
 * settings.gradle.kts: names the AutoPCB Android project and where Gradle finds
 * plugins and libraries. Google's mirror of Maven Central comes first: Maven Central
 * answers CI runners with 429 and Gradle stops at a server error, not trying the next
 * repository.
 *
 * Copyright: GRANDE Robots and Aaron John Sabu
 */

pluginManagement {
    repositories {
        google()
        maven("https://maven-central.storage-download.googleapis.com/maven2/")
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        maven("https://maven-central.storage-download.googleapis.com/maven2/")
        mavenCentral()
    }
}

rootProject.name = "autopcb-android"
include(":app")
