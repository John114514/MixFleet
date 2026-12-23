import org.gradle.api.tasks.Copy

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.chaquo.python")
}

val repoRoot = rootProject.projectDir.resolve("../../..").canonicalFile
val probeRoot = rootProject.projectDir.resolve("..").canonicalFile
val generatedPythonDir = layout.buildDirectory.dir("generated/python")
val probeAbi = providers.gradleProperty("probeAbi").orElse("arm64-v8a")

// The prototype must not fork the shared core: copy the platform-neutral subset
// from the repository into the build dir right before Chaquopy packages Python.
val syncSharedCore by tasks.registering(Copy::class) {
    from(repoRoot) {
        include(
            "mixfleet/__init__.py",
            "mixfleet/util.py",
            "mixfleet/errors.py",
            "mixfleet/contracts/__init__.py",
            "mixfleet/contracts/states.py",
            "mixfleet/contracts/schema_lite.py",
            "mixfleet/pipeline/__init__.py",
            "mixfleet/pipeline/planner.py",
            "mixfleet/pipeline/builder.py",
            "mixfleet/publish/__init__.py",
            "mixfleet/publish/platforms.py",
        )
    }
    into(generatedPythonDir)
}

tasks.configureEach {
    if (name == "preBuild" || (name.contains("Python") && name.contains("Merge", ignoreCase = true))) {
        dependsOn(syncSharedCore)
    }
}

android {
    namespace = "com.mixfleet.stackprobe"
    compileSdk = 35
    buildToolsVersion = "35.0.0"

    defaultConfig {
        applicationId = "com.mixfleet.stackprobe"
        minSdk = 24
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0-probe"
        ndk {
            abiFilters += probeAbi.get()
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    buildFeatures {
        compose = true
    }
    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
    sourceSets["main"].assets.srcDir(probeRoot.resolve("fixtures"))
    sourceSets["main"].assets.srcDir(repoRoot.resolve("contracts/schema"))
    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }
}

chaquopy {
    defaultConfig {
        version = "3.13"
        buildPython(System.getenv("PROBE_BUILD_PYTHON") ?: "python")
    }
    sourceSets {
        getByName("main") {
            srcDir("src/main/python")
            srcDir(generatedPythonDir)
            srcDir(probeRoot.resolve("shared"))
        }
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.10.01")
    implementation(composeBom)
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")
    implementation("com.arthenica:ffmpeg-kit-full-gpl:6.0-2")
    debugImplementation("androidx.compose.ui:ui-tooling")
}
