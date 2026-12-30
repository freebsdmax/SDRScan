# SDR Scan client - Android (Kotlin / Jetpack Compose)

Native Android application. Foreground service keeps the WebSocket, live
playback and local recording alive with the screen off.

## Build

Requirements: JDK 17, Android SDK with platform 34 and build-tools 34.
`local.properties` must point at your SDK (`sdk.dir=...`).

```bash
cd client/android
gradle assembleDebug
```

APK: `app/build/outputs/apk/debug/app-debug.apk`.

Install:

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

Or open the `client/android` folder in Android Studio and press Run.

## First run

1. Enter the server IP in the **IP / хост** field and the port in **порт**
   (default `47391`). Both are saved automatically.
2. Tap **On**. The phone and the server must be on the same network
   (or reachable over VPN).
3. Allow notifications - the foreground service notification keeps the
   connection alive.
4. The **Сканер** tab shows status and lets you start/stop scanning and
   toggle live audio.
5. The **Спектр** tab has live controls (RF gain with the receiver's real max
   range, and **⏺ Записати IQ** — one or several receivers can be selected in
   multi-SDR; each writes a `cu8` file named with its frequency range).
6. The **Профіль** tab edits frequencies/ranges and applies them to the server.
7. The **Записи** tab syncs the server archive, lists local recordings and shows
   server IQ recordings (`<low>-<high>MHz.cu8`) with delete/refresh.
8. The **Пристрої** tab shows role, Fs, frequency range, RF gain max and the
   receiver hardware settings (LNA/VGA/AMP, antenna, filter, bias tee, USB
   format/buffers, master clock, REF/PPS, PPM, R820T, direct sampling, AGC).

## Architecture

- `MainActivity` - Compose UI.
- `SdrService` - foreground service; owns `SdrClient`, `AudioTrack`,
  the WAV writer and the sync worker.
- `SdrState` - shared `StateFlow`s between the service and the UI.
- `SdrClient` - OkHttp WebSocket + REST.
- `LocalStore` - JSON index and files in `filesDir/recordings`.

## Behaviour

- While connected, every signal is written locally as a WAV file named
  `2026-12-13_14-35-22_PMR446.wav` (date, time, profile name or frequency).
- If the app is killed or loses the network, the server keeps recording.
- On reconnect the client downloads missing recordings automatically.
- "Видаляти з сервера після синхронізації" is **off by default**; enable it
  in the Записи tab if you want the server copies removed.
- "Зберігати на зовнішній пам'яті" switches the save folder to
  `Android/data/com.sdrscan.client/files/recordings`.
- Local recordings are app-private; export via the Files app or `adb pull`.

## Notes

- `usesCleartextTraffic=true` because the server speaks plain HTTP on the
  LAN. For internet exposure put it behind HTTPS/VPN.
- minSdk 26, targetSdk 34.
- The APK is debug-signed; for distribution create a release keystore.
