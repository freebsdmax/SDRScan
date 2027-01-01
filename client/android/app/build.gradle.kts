// SPDX-License-Identifier: GPL-3.0-or-later
plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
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
    namespace = "com.sdrscan.client"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.sdrscan.client"
        minSdk = 26
        targetSdk = 34
        versionCode = appVersionCode
        versionName = appVersionName
    }

    signingConfigs {
        create("release") {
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
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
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

    testOptions {
        unitTests.isReturnDefaultValues = true
    }

    composeOptions {
        kotlinCompilerExtensionVersion = "1.5.8"
    }

    packaging {
        resources.excludes += "/META-INF/{AL2.0,LGPL2.1}"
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
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20231013")
}
