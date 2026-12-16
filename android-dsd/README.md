# DSD-FME для Android APK

Нативний декодер DSD-FME + mbelib для SDR Scan Server (Android). Збирається
як PIE-виконуваний файл під Android NDK і пакується в APK як
`lib/<abi>/libsdr_dsd_fme.so` (Android дозволяє `exec()` лише з
`nativeLibraryDir`). Сервер знаходить його через `SDRSCAN_DSD_FME`, який
виставляє `server_launcher.py` з шляху `applicationInfo.nativeLibraryDir`.

## Що всередині

- `src/dsd-fme/` — джерела DSD-FME (lwvmobile/dsd-fme), режим stdin/stdout
  (`-i - -o - -s 48000`), без RTL-SDR/PulseAudio/PortAudio/ncurses UI.
- `src/mbelib/` — бібліотека MBE (lwvmobile/mbelib).
- `stubs/` — мінімальні заміни для Android:
  - `sndfile.h` + `sndfile_shim.c` — буферизоване читання raw PCM16 LE зі
    stdin (`sf_read_short`) і запис raw PCM16 LE; WAV-файли сервер не
    використовує;
  - `pulse/*.h` + `pulse_stubs.c` — заглушки PulseAudio (не викликаються в
    stdin/stdout режимі);
  - `ncurses.h` + `ncurses_stubs.c` — порожній інтерфейс замість ncurses;
  - `sys/soundcard.h` — константи OSS для компіляції невикористовуваних шляхів.

## Збірка

Потрібні Android SDK + NDK 27 і CMake 3.22.1 (шляхи як у `tools/build_usb.ps1`):

```powershell
powershell -ExecutionPolicy Bypass -File tools\build_android_dsd.ps1
```

Скрипт збирає `arm64-v8a` і `x86_64`, стрипає та копіює результат у
`server/android-app/app/src/main/jniLibs/<abi>/libsdr_dsd_fme.so`.
Після цього APK сервера збирається звичайним `gradlew assembleRelease`.
