pluginManagement {
    repositories {
        gradlePluginPortal()
        google()
        mavenCentral()
    }
    plugins {
        id("com.android.library") version "8.6.1"
        id("com.android.application") version "8.6.1"
        id("org.jetbrains.kotlin.android") version "2.0.21"
        id("org.jetbrains.kotlin.plugin.compose") version "2.0.21"
    }
}

dependencyResolutionManagement {
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.name = "mixfleet-stack-probe-b-kmp"

include(":shared", ":desktopApp")

// Android target requires Android SDK + JDK 17+. Enable with -PwithAndroid=true.
if (providers.gradleProperty("withAndroid").orNull == "true") {
    include(":androidApp")
}
