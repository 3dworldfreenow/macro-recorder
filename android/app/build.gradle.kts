plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.keypresser.touch"
    compileSdk = 34
    defaultConfig {
        applicationId = "com.keypresser.touch"
        minSdk = 24
        targetSdk = 34
        val run = (System.getenv("GITHUB_RUN_NUMBER") ?: "1").toInt()
        versionCode = run
        versionName = "2.$run"
    }
    buildTypes {
        release { isMinifyEnabled = false }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

// the same window as the PC app's "New look"
val copyWebUi by tasks.registering(Copy::class) {
    from("../../webui/main.html")
    into("src/main/assets")
}
tasks.named("preBuild") { dependsOn(copyWebUi) }
