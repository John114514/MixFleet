import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    kotlin("jvm")
    application
}

kotlin {
    compilerOptions.jvmTarget.set(JvmTarget.JVM_17)
}

dependencies {
    implementation(project(":shared"))
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")
}

application {
    mainClass.set("com.mixfleet.probe.b.desktop.DesktopMain")
}

tasks.register<JavaExec>("runSlice") {
    group = "probe"
    description = "Run the desktop vertical slice: import -> mix 1 -> publish receipt"
    mainClass.set("com.mixfleet.probe.b.desktop.DesktopMain")
    classpath = sourceSets["main"].runtimeClasspath
}
