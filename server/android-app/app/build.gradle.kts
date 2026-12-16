plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val appVersionName: String = rootProject.file("../../VERSION")
    .takeIf { it.exists() }?.readText()?.trim().orEmpty().ifEmpty { "0.2.2" }
val appVersionCode: Int = run {
    val parts = appVersionName.substringBefore('-').split('.')
    val nums = List(3) { parts.getOrNull(it)?.toIntOrNull() ?: 0 }
    nums[0] * 10000 + nums[1] * 100 + nums[2]
}

android {
    namespace = "com.sdrscan.server"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.sdrscan.server"
        minSdk = 26
        targetSdk = 34
        versionCode = appVersionCode
        versionName = appVersionName

        ndk {
            // x86_64 for the emulator, arm64 for real phones
            abiFilters += listOf("x86_64", "arm64-v8a")
        }
    }

    signingConfigs {
        create("release") {
            // Filled from GitHub Actions secrets; without them the release
            // build is left unsigned and the debug build keeps using the
            // automatic debug keystore.
            val ks = System.getenv("KEYSTORE_FILE").orEmpty()
            val ksPass = System.getenv("KEYSTORE_PASSWORD").orEmpty()
            val alias = System.getenv("KEY_ALIAS").orEmpty()
            val keyPass = System.getenv("KEY_PASSWORD").orEmpty()
            if (ks.isNotBlank() && file(ks).exists() &&
                ksPass.isNotBlank() && alias.isNotBlank() && keyPass.isNotBlank()
            ) {
                storeFile = file(ks)
                storePassword = ksPass
                keyAlias = alias
                keyPassword = keyPass
                enableV1Signing = true
                enableV2Signing = true
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (signingConfigs.getByName("release").storeFile != null) {
                signingConfig = signingConfigs.getByName("release")
            }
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

    composeOptions {
        kotlinCompilerExtensionVersion = "1.5.8"
    }

    packaging {
        resources.excludes += "/META-INF/{AL2.0,LGPL2.1}"
        // The bundled rtl_tcp executable must exist as a real file so it can be
        // exec()ed from nativeLibraryDir; compressed-in-APK libs are not.
        jniLibs.useLegacyPackaging = true
    }
}

chaquopy {
    defaultConfig {
        version = "3.11"
        pip {
            install("fastapi==0.99.1")
            install("uvicorn==0.30.6")
            install("pydantic<2")
            install("wsproto")
            install("numpy")
        }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.12.0")
    implementation("androidx.activity:activity-compose:1.8.2")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.7.0")
    implementation("androidx.lifecycle:lifecycle-service:2.7.0")

    implementation(platform("androidx.compose:compose-bom:2024.02.00"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-graphics")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.foundation:foundation")

    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.7.3")
}
