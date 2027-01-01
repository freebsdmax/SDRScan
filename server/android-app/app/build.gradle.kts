// SPDX-License-Identifier: GPL-3.0-or-later
plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val appVersionName: String = rootProject.file("../../VERSION")
    .takeIf { it.exists() }?.readText()?.trim().orEmpty().ifEmpty { "0.2.6" }
val appVersionCode: Int = run {
    // 0.2.5a -> 20501, 0.2.6f -> 20606, 0.2.6 -> 20699: letter betas sort
    // below the stable release of the same version but above the previous
    // patch, so the final 0.2.6 APK updates over any 0.2.6a..f beta.
    val match = Regex("""^(\d+)\.(\d+)\.(\d+)([A-Za-z]*)(?:[.-].*)?$""").matchEntire(appVersionName)
    if (match != null) {
        val major = match.groupValues[1].toIntOrNull() ?: 0
        val minor = match.groupValues[2].toIntOrNull() ?: 0
        val patch = match.groupValues[3].toIntOrNull() ?: 0
        val suffix = match.groupValues[4].lowercase()
        val pre = if (suffix.isEmpty()) 99 else {
            val ch = suffix.first()
            if (ch in 'a'..'z') (ch - 'a' + 1).coerceIn(1, 99) else 1
        }
        major * 100000 + minor * 10000 + patch * 100 + pre
    } else {
        val parts = appVersionName.split('.')
        val nums = List(3) {
            parts.getOrNull(it)
                ?.takeWhile { ch -> ch.isDigit() }
                ?.toIntOrNull() ?: 0
        }
        nums[0] * 100000 + nums[1] * 10000 + nums[2] * 100
    }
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
    }

    // Server builds:
    //  - sdrplay: UNIVERSAL apk for arm64-v8a, armeabi-v7a and x86_64.
    //    The SDRplay RSP API bridge (src/sdrplay/jniLibs) is packaged for
    //    arm64-v8a; on 32-bit ARM/x86_64 it is simply unavailable at runtime
    //    (UsbSdr.sdrplaySupported checks Process.is64Bit() and the native libs).
    //  - nosdrplay: legacy arm64-v8a + x86_64 + armeabi-v7a build without
    //    SDRplay libraries (B200 UHD bridge is available on arm64-v8a only).
    flavorDimensions += "sdrplay"
    productFlavors {
        create("sdrplay") {
            dimension = "sdrplay"
            manifestPlaceholders["appLabel"] = "SDR Scan Server"
            buildConfigField("boolean", "SDRPLAY_SUPPORTED", "true")
            ndk {
                abiFilters += listOf("x86_64", "arm64-v8a", "armeabi-v7a")
            }
        }
        create("nosdrplay") {
            dimension = "sdrplay"
            applicationIdSuffix = ".nosdrplay"
            versionNameSuffix = "-nosdrplay"
            manifestPlaceholders["appLabel"] = "SDR Scan Server (без SDRplay RSP)"
            buildConfigField("boolean", "SDRPLAY_SUPPORTED", "false")
            ndk {
                abiFilters += listOf("x86_64", "arm64-v8a", "armeabi-v7a")
            }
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
        buildConfig = true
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
            // pydantic 2 needs pydantic-core (Rust), which has no Chaquopy
            // Android wheels; _pydantic_compat.py bridges the v2 APIs we use.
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
