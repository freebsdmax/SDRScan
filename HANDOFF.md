# SDR Scan — памятка для следующей сессии (Linux / все платформы)

Обновлено: 2026-12-22. Версия проекта: `0.2.5a` — бета-релиз для проверки
(тег `v0.2.5a`, GitHub Release с пометкой «бета-реліз для перевірки»), ветка `main`.
Предыдущий коммит перед Android-мульти: `63fd1d5`; Android-мульти — `7a1bc6f`; версия
`0.2.5a` и правки сравнения версий/Android versionCode закоммичены следующим локальным
коммитом и отправлены с тегом.

Эта памятка нужна, чтобы в новой сессии на Linux не начинать с нуля: контекст прошлого
диалога не переносится, но исходники и этот файл — переносятся. Если пользователь указал
папку с исходниками, сначала прочитать `HANDOFF.md`, затем `git status`, `git log -5`.

> **Виправлення документації після рев'ю (2026-12-27): `librtlsdr` замість `rtl_tcp`, маркери спектра.**
> - Документація помилково описувала `rtl_tcp` як основний шлях для RTL-SDR. Насправді
>   в `auto` сервер (Python і Rust) відкриває RTL-SDR **напряму через `librtlsdr`**
>   (`librtlsdr.dll` / `librtlsdr.so`), без `rtl_tcp.exe`; `rtl_tcp` — лише legacy-фолбек,
>   якщо бібліотека недоступна, явний бекенд `rtltcp` (віддалений `rtl_tcp`) або внутрішні
>   локальні потоки Android-застосунку. Виправлено `docs/help/src/*` (index, description,
>   modes, reference, server-windows/linux/android, troubleshooting),
>   `docs/wiki/{Home,Quick-Start,Server,Reference-and-Troubleshooting,Spectrum-and-IQ}.md`,
>   `README.md`, `docs/PROTOCOL.md`, `docs/ARCHITECTURE.md`, а також описи в
>   `tools/ui_docs/ui_docs_data.py` (інтерфейс сервера/клієнта).
> - Уточнено поведінку без реальних SDR: Python-ядро чекає гарячого підключення (порожня
>   панорама), Rust-ядро переходить на `Mock SDR`; демо-режим — галочкою «Демо-режим».
> - Виправлено позиції маркерів **24–28** на скріншоті «Спектр» (Усередн., Рівний шум,
>   Фільтр аудіо, Авто/Скинути, Кадри/с) — тепер відповідають підписам; перегенеровано
>   скріншоти й усі сторінки/PDF/CHM (`tools/ui_docs/build_ui_docs.py`, `tools/build_docs.py`).

> **Повна переробка документації + версія 0.2.6b (2026-12-27, готується пре-реліз).**
> - Версію піднято `tools/set_version.py 0.2.6b` (VERSION, csproj, Rust, Qt/GTK, Android
>   gradle, installer .iss, README, Home.md, description.html, PROTOCOL.md). Додано
>   чернетку release notes `docs/releases/v0.2.6b.md` (Rust self-update, фікс 90.4 WFM,
>   перевстановлення тієї самої версії, документація). Нічого не комічено/не запушено/не
>   опубліковано.
> - **Інтерфейс уніфіковано**: Windows WPF і Linux Qt мають однакові вікна, тому довідник
>   використовує один набір з **17 анотованих скріншотів** (12 клієнт + 5 сервер,
>   **208 виносок**) замість 32; Qt-скріни лишилися тільки як ілюстрації на сторінках
>   Linux-клієнта/сервера (`client-linux-qt-scanner.png`, `server-linux-qt.png`).
>   Прибрано застарілі `client-linux-qt-*`/`server-linux-qt-*` анотовані файли.
> - Новий відтворюваний генератор у репо: `tools/ui_docs/` (`ui_docs_data.py`,
>   `annotate_ui_docs.py`, `build_ui_docs.py`, `README.md`); сирі скріни — у
>   `docs/screenshots/raw/` (`wpf_*.png`, перезняті на новому встановленому клієнті
>   0.2.6a: вкладки, діалоги, диспетчер задач із даними, оновлення з кнопкою
>   «Перевстановити»). Генерація: `qtvenv\Scripts\python.exe tools\ui_docs\build_ui_docs.py`.
> - Сторінки інтерфейсу тепер: wiki `Interface-Guide.md` (огляд + відмінності платформ),
>   `Interface-Client.md`, `Interface-Server.md`; help `interface.html`,
>   `interface-client.html`, `interface-server.html`. Нова сторінка
>   `docs/wiki/Updates.md` + `docs/help/src/updates.html` (оновлення/перевстановлення).
> - **Переписано/оновлено всі 18 help-сторінок** (`index`, `quickstart`, `interface*`,
>   `server-*`, `client-*`, `usage`, `updates`, `modes`, `proscan`, `description`,
>   `reference`, `troubleshooting`) — без старих розділів «Оновлення 0.2.4/0.2.5a»,
>   актуальні Android-вкладки (`Пристрої`, а не «USB / RTL-SDR»), Qt 6 як основний
>   Linux-клієнт/сервер, `description` з версією 0.2.6b і патернами для `set_version.py`.
>   Wiki: `Home.md`, `_Sidebar.md`, `_Footer.md`, `Quick-Start.md`, `Clients.md` (секція
>   «Оновлення» тепер веде на `Updates`), `Server.md`, `Scanner.md`,
>   `Spectrum-and-IQ.md`, `Recordings-and-Analysis.md`, `Reference-and-Troubleshooting.md`;
>   виправлено посилання, версії, Android-вкладки, застарілі 0.2.4-поради.
> - CSS: додано стилі `.ui-params`, `.callout-num`, `.shot-note`, `.guide-cards`,
>   `.guide-toc`, `.shot-grid` у `site.css` і `styles.css`; у PDF зменшено висоту
>   скріншотів до 190 мм, таблиці параметрів не рвуться посеред рядка.
> - Перевірено: `tools/build_docs.py` → 18 сторінок сайту; PDF
>   `Інструкція_з_налаштування.pdf` 60 сторінок, `Опис_програми.pdf` 10 сторінок, CHM
>   2.0 МБ; лінкчекер (`check_docs.py` у temp) — 0 відсутніх зображень/сторінок/якорів;
>   візуальна перевірка сайту (Edge headless) і PDF (PyMuPDF рендер сторінок).
> - Локально на ПК досі встановлено збірки **0.2.6a** з виправленнями (клієнт/сервер
>   зібрані до підняття версії; сервер працює на mock, Fobos не перелічився). Після
>   схвалення документації: перезібрати/встановити 0.2.6b, закомітити/запушити тег і
>   пре-реліз.

> **Перевстановлення тієї самої версії (2026-12-27, після 0.2.6a).**
> - У відповіді кожного каналу з'явилося поле `reinstall: true`, коли останній реліз
>   каналу збігається з поточною версією й має потрібний файл (`available` лишився
>   тільки для новіших версій; реліз, старіший за поточний, або без файлу → обидва
>   `false`). Реалізовано в `shared/UpdateChecker.cs`, `qt_backend.py`,
>   `server/core/app/updater.py`, `rust-server/src/updater.rs`; Android-дзеркало
>   `updater.py` синхронізовано. `POST /api/update/start` приймає `version`, що
>   дорівнює поточній (Python і Rust), і ставить реліз поверх.
> - Діалог оновлення WPF (`UpdateDialog.cs`) і Qt (`qt_update.py`): коли `reinstall`,
>   кнопка стає **«Перевстановити»**, у деталях — пояснення, канал показує
>   `· встановлено`; для сервера після `restarting` клієнт чекає саме новий процес
>   (не вірить `/api/health` зі старою версією, поки не було розриву зв'язку або
>   статусу `done`), бо при перевстановленні версія не змінюється.
> - Перевірки: `tests/test_updater.py` — 11 OK (додано `test_same_version_reinstall_job`),
>   `tests/test_updater.py + tests/test_wideband.py` — 56 OK, `cargo test --release
>   --locked --offline` — 135/135 OK (оновлений `channel_selection_stable_beta` +
>   e2e-перевстановлення в `end_to_end_tarball_update_over_http`); WPF `dotnet build
>   -c Release` — 0 warnings/errors; Qt-діалог і `wait_for_server_update` перевірено
>   offscreen-скриптами (`test_qt_update_reinstall.py`, `test_wait_server_update.py`).
>   Наживо свіжий WPF-білд (`client/windows/SdrScan.Wpf/bin/Release/net8.0-windows/
>   SdrScan.exe`, версія 0.2.6a) відкрив діалог проти GitHub: кнопка «Перевстановити»
>   активна, канал `0.2.6a · встановлено`, скріншот
>   `C:\Users\Max\AppData\Local\Temp\opencode\wpf_update_reinstall_live.png`.
>   Сервер у `C:\Program Files\SDR Scan Server` поки старий білд 0.2.6a без `reinstall`
>   — після наступного складання/встановлення ядра й перезапуску сервера з'явиться і
>   для сервера; живий сервер зараз на mock (Fobos не перелічився).
> - Документація: `docs/wiki/Interface-Guide.md` + `docs/help/src/interface.html`
>   (оновлено описи діалогу оновлення, перегенеровано з `ui_docs_data.py`/
>   `build_ui_docs.py`), `Clients.md`, `Server.md`, `Reference-and-Troubleshooting.md`,
>   `PROTOCOL.md`, `docs/help/src/description.html`, `README.md`,
>   `client/linux/sdrscan_qt/README.md`; повністю перезібрано сайт/PDF/CHM
>   (`tools/build_docs.py`).
> - Усі зміни після `v0.2.6a` досі локальні (не комічені/не запушені/release не
>   створювався).

> **Rust self-update + фікс записів WFM на 90.4 (2026-12-27, після 0.2.6a).**
> - `rust-server/src/updater.rs` — ті самі `/api/update/check`, `/api/update/start`,
>   `/api/update/status`, що й у Python-ядрі; HTTPS через системний `curl`/`wget`,
>   SHA-256 власний (std), Linux tar.gz через `tar` (зберігає `config.json`,
>   `.venv`, дані; перезапуск helper'ом/systemd/GUI), Windows — тихий
>   `SDRScan-Server-Setup.exe /VERYSILENT /UPDATE=1 /MERGETASKS="!sdrplay,!desktopicon"`
>   через `ShellExecuteW("runas")`; статус у `update-status.json`. Тести:
>   `cargo test` 135/135 (є e2e HTTP+tar тест). Документація: Python+`Rust` `0.2.6b+`
>   підтримують оновлення, Android-сервер — ні (APK через систему).
>   Увага: тестовий Rust-бінарник 0.2.6a вручну покладено в
>   `C:\\Program Files\\SDR Scan Server\\sdrscan-server-rust.exe`; після перезапуску
>   Fobos не перелічився в PnP (можливо, USB завис після force-kill) — сервер стартував
>   на mock; для перевірки SDR перепідключити Fobos і перезапустити ядро.
> - Фікс «90.4 пише то 30 с, то 4 с»: у `rust-server/src/wideband.rs` і
>   `server/core/app/wideband.py` (та Android-дзеркалі) WFM guard 0.75×смуги (150 кГц)
>   замість 0.55× (110 кГц), кластеризація `nearest_peak` за частотою піку, і
>   `recording_fits_visit` — у тайлі з лімітом часу кандидат стартує лише якщо повний
>   30-с запис + hold встигає до дедлайну тайла. Rust 130/130, Python 45/45; наживо
>   на Fobos (до перезапуску) 90.3875 і 90.4125 писалися по 30 011 мс без дублів.
> - Зміни після `v0.2.6a` локальні (не комічені): `rust-server/src/{main,updater,wideband}.rs`,
>   `server/core/app/wideband.py`, Android wideband, `tests/test_wideband.py`,
>   `docs/PROTOCOL.md`, `docs/wiki/{Clients,Reference-and-Troubleshooting,Server}.md`,
>   `client/linux/sdrscan_qt/README.md`, `HANDOFF.md`.

> **Оновлення з вибором «клієнт/сервер» і каналу «стабільний/бета» + тихе
> оновлення сервера (2026-12-27).**
> - Серверне ядро (`server/core/app/updater.py`, ендпоінти в `main.py`):
>   `GET /api/update/check` (GitHub Releases `?per_page=30`, канали `stable` = без
>   `prerelease` і без літерного суфікса тега, `beta` = усі не-draft релізи; 1 запит
>   повертає обидва канали), `POST /api/update/start` (`{channel, version}`),
>   `GET /api/update/status` (`checking → downloading → verifying → applying →
>   restarting → done/error`, статус у `update-status.json` поруч зі `state.json`,
>   переживає перезапуск). SHA-256 звіряється за `SHA256-distrib.txt` релізу.
>   Linux `tarball`: безпечне розпакування `sdrscan-server-linux.tar.gz` (без
>   `..`/symlink), копіювання файлів поверх теки сервера зі збереженням
>   `config.json`, `.venv` і даних; перезапуск: GUI-керований процес
>   (`SDRSCAN_GUI_MANAGED=1`, GUI ловить `update-restart.flag` і перезапускає ядро;
>   Qt/GTK GUI оновлено), systemd (`INVOCATION_ID` → exit 1 під `Restart=on-failure`),
>   або відокремлений helper `update-restart.py` для `run.sh`. Windows `installer`:
>   завантажує `SDRScan-Server-Setup.exe`, запускає через `ShellExecuteW runas` з
>   `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /CLOSEAPPLICATIONS
>   /FORCECLOSEAPPLICATIONS /UPDATE=1 /MERGETASKS="!sdrplay,!desktopicon"`; `[Run]`
>   installer'а з `Check: IsUpdate` перезапускає `SdrScanServerGui.exe --start`.
>   Android/джерельний запуск на Windows → `can_update: false` з причиною; Rust
>   сервер ендпоінтів не має (клієнт показує «не підтримує»). Тести:
>   `tests/test_updater.py` (10 OK), живий temp-сервер `api_update_live_test.py`;
>   Python-ядро Windows `dist/windows/build/sdrscan-server.exe` перезібрано з
>   `updater.py` (PyInstaller через `build-new` → підміна, бо старий exe тримав
>   запущений mock 47641).
> - Qt-клієнт: `qt_backend.py` — `check_updates`/`select_release_channel`/
>   `check_for_update(channel)`, `fetch_server_update_info`/`start_server_update`/
>   `get_server_update_status`/`fetch_server_health`; новий `qt_update.py` —
>   темний діалог «Оновлення SDR Scan» (вибір Клієнт/Сервер, Стабільний реліз/Бета
>   (пререліз), версії/описи, прогрес, «Сторінка релізу»); клієнтське оновлення
>   розпаковує `sdrscan-client-linux-qt.tar.gz` (перевірка SHA-256, `.venv`
>   зберігається) і перезапускається; серверне — `POST /api/update/start` + полінг
>   статусу/health після перезапуску. `main.py`: кнопка «Оновлення» завжди відкриває
>   діалог, у `hello` зберігається `self.server_version`. Перевірено offscreen:
>   `render_update_dialog.py`, `qt_update_test.py` (усе OK), прев'ю
>   `dist/linux-client-preview/qt-update-dialog*.png`. `sdrscan-client-linux-qt.tar.gz`
>   і `sdrscan-server-linux.tar.gz` перезібрані, 0 розбіжностей; `.github/workflows/
>   build.yml` тепер кладе Qt-клієнтський tar у реліз і передає його в make_distrib.
> - Документація оновлена: `docs/PROTOCOL.md` (розділ `/api/update/*`),
>   `docs/wiki/{Clients,Reference-and-Troubleshooting,Server}.md`,
>   `client/linux/sdrscan_qt/README.md`, `docs/help/src/description.html`.
> - WPF-клієнт: `shared/UpdateChecker.cs` — `CheckChannelsAsync` (обидва канали,
>   `SDRSCAN_UPDATE_API_URL` для тестів; старий `CheckAsync` лишився сумісним для
>   Windows-сервера), `DownloadFileAsync`/`GetExpectedChecksumAsync`/`ComputeSha256Async`;
>   `SdrClient.cs` — `GetUpdateCheckAsync`/`StartServerUpdateAsync`/
>   `GetUpdateStatusAsync`/`GetHealthAsync` + DTO; новий `UpdateDialog.cs` (59 КБ,
>   темний frameless-діалог 620×600: Клієнт/Сервер, Стабільний реліз/Бета (пререліз),
>   версії/описи, прогрес, «Сторінка релізу», «Оновити»/«Скасувати»; сервер опитується
>   кожні 350 мс + `/api/health` після перезапуску; клієнт тихо ставить
>   `SDRScan-Client-Setup.exe` з перевіркою SHA-256, `Verb=runas` і `/VERYSILENT ...
>   /UPDATE=1`, потім закриває застосунок); `MainWindow.xaml.cs` — `Update_Click`
>   завжди відкриває `UpdateDialog` і оновлює напис кнопки за результатом; стартовий
>   тихий чек лишився. WPF publish і server GUI publish `--no-restore` пройшли.
>   Наживо перевірено: обидва діалоги на фейковому GitHub API
>   (`fake_update_api.py`, порт 47820) — скріншоти
>   `C:\Users\Max\AppData\Local\Temp\opencode\wpf_update_dialog*.png`.
> - Інсталятори `installer/windows/{client,server}.iss`: додано
>   `CloseApplications=yes`, `RestartApplications=no`, `[Code] IsUpdate` і `[Run]`-
>   записи для тихого `/UPDATE=1` (перезапуск `SdrScan.exe` / `SdrScanServerGui.exe
>   --start` від імені оригінального користувача); ISCC зібрав обидва setup-и
>   (`SDRScan-Server-Setup.exe` 161 641 169 Б, `SDRScan-Client-Setup.exe` 67 243 062 Б),
>   вони тихо встановлені в `C:\Program Files\SDR Scan{ Server, Client}` (конфіг
>   користувача не чіпали); новий WPF-клієнт запущено (pid 8736).
> - Демо-mock на 47641 перезапущено з новим `sdrscan-server.exe` (frozen, тепер має
>   `/api/update/*`; env `SDRSCAN_UPDATE_API_URL` більше не заданий для нього —
>   звичайний GitHub), Qt-клієнт на ньому працює; Qt-сервер на 47691 (source,
>   temp config) теж живий. Фейковий API на 47820 зупинено. Перевірено: фейковий
>   /api/update/check на mock 47641 повертає `mode=installer can=True beta=0.2.7a`.

> **GUI сервера Linux на Qt 6 / PySide6 + фільтр звуку WPF (2026-12-27).**
> - **Серверне вікно Qt:** `server/linux/sdrscan_server_qt/` (`main.py` ~1820 рядків,
>   `qt_theme.py`, `install.sh`, `run.sh`, `sdrscan-server-gui.desktop`,
>   `sdrscan-server.png`, `README.md`) — повний паритет із GTK-вікном
>   (`../sdrscan_server_gtk/app.py`): шапка `⌁ SDR Scan SERVER ● працює/зупинено` +
>   «⟳ Оновлення», вкладки Сервер / Сканування / Пристрої / UVD-декодер / Налаштування,
>   запуск/зупинка ядра `core/app/main.py` (env `PYTHONPATH`, `SDRSCAN_CONFIG/STATE/
>   BACKEND/RTL_TCP_PORT/AUTO_RTL`, `_server_python` через `SDRSCAN_SERVER_PYTHON` →
>   `server/linux/.venv/bin/python` → `sys.executable`; POSIX `killpg` TERM→KILL, на
>   Windows `CREATE_NEW_PROCESS_GROUP` + `terminate`/`taskkill`), журнал із потоку
>   через Qt Signal, полінг `state.json` що 1 с + адреси кожні 5 с, ProScan
>   імпорт/експорт/очищення (запущене ядро — `POST /api/profile`, зупинене — атомарний
>   запис `data/profile.json`), `logic.py` береться з `../sdrscan_server_gtk`,
>   `proscan` — з `../common|../../shared`; налаштування в `~/.config/sdrscan/server-gui.json`,
>   автозапуск `~/.config/autostart/sdrscan-server-gui.desktop` → `linux/run-gui.sh --start`
>   (тест-перевизначення `SDRSCAN_AUTOSTART`), `--start` або `auto_start`. Оновлення:
>   `UPDATE_ASSET = "sdrscan-server-linux.tar.gz"`. Перевірено на Windows/qtvenv:
>   `py_compile` OK; 153 функціональних + 22 env/fake-core + 31 з реальним ядром
>   (mock, порт 47681, старт/стоп/закриття без залишків) OK; рендер 13 екранів
>   (`C:\Users\Max\AppData\Local\Temp\opencode\server_qt_shots\`), зокрема з
>   розпакованого тарболу. На реальному Linux X11/Wayland ще не запускалось.
>   Вікно без системної рамки: темна шапка сама править за title bar (перетягування
>   через `startSystemMove()`, подвійний клік — maximize, кнопки `─`/`□`/`✕` справа,
>   `QSizeGrip` у статус-барі) — білої системної смуги немає, як у Qt-клієнта;
>   стартове вікно центрується на екрані.
>   Далі за відгуками (2026-12-27): вкладки перенесено в самий верх вікна, в один
>   рядок заголовка як у Windows-сервері (лого · SERVER · вкладки · по центру
>   `● працює` · «⟳ Оновлення» · `─ □ ✕`; окремий TabBar прибрано; мін. ширина
>   1060). Вкладка «Сканування» — як у Windows-сервері: одна картка, зверху стан,
>   ряд кнопок «Імпорт ProScan…» / «Експорт ProScan…» / «Очистити список» зі
>   статусом ProScan поруч, нижче темне моно-поле профілю. «Налаштування» — як у
>   Windows-сервері: заголовок «Налаштування сервера» 20px, версія, підзаголовок,
>   дві колонки карток (ліворуч СЕРВЕР + RTL-SDR / RTL_TCP + FOBOS SDR + HACKRF ONE,
>   праворуч ЗБЕРІГАННЯ + АВТОЗАПУСК), знизу зелена кнопка «Зберегти налаштування»
>   + «📂 Конфіг». Поля «Частота дискретизації, Гц» для Fobos і HackRF прибрано з
>   GUI (лишились серійні номери; значення далі зберігаються в `config.json`, бо
>   `logic.build_config` бере їх із поточного конфігу). Чекбокси — темні з зеленою
>   заливкою (`assets/check.png`). Виправлено обрізання тексту активної вкладки
>   (жирний шрифт не вміщався) і в сервері, і в Qt-клієнті: однакова вага шрифту
>   600 для звичайного й активного стану (`qt_theme.py` обох). Виправлено
>   unscoped `setStyleSheet("background: transparent")` на контейнері налаштувань,
>   який з'їдав фон кнопки збереження/індикаторів чекбоксів.
>   Уточнення від користувача: картки «FOBOS SDR (LIBUSB)» і «HACKRF ONE
>   (LIBHACKRF)» прибрано з вкладки «Налаштування» повністю (не лише поля Fs);
>   `fobos_serial` / `fobos_sample_rate` / `hackrf_serial` / `hackrf_sample_rate`
>   лишаються в `config.json` і зберігаються `logic.build_config` без змін.
>   На вкладці «Налаштування» тепер лише 4 картки, як у Windows-сервері:
>   СЕРВЕР + RTL-SDR / RTL_TCP ліворуч, ЗБЕРІГАННЯ + АВТОЗАПУСК праворуч.
>   За відгуком користувача (2026-12-27): діалоги Qt-клієнта «Пропущені частоти»
>   й «Фільтр запису» теж зроблено темними без світлої системної рамки —
>   `_DialogTitleBar` / `_setup_themed_dialog` у `client/linux/sdrscan_qt/
>   qt_dialogs.py` (рамка 40 px `#141c26`, іконка, назва, `✕` з червоним hover;
>   у «Диспетчері задач» ще `─ □`; перетягування через `startSystemMove()`).
>   `qt_dialogs_exec_test.py` і `qt_dialogs_inflight_test.py` проходять; прев'ю
>   `dist/linux-client-preview/qt-ignored-dialog.png`, `qt-filter-dialog.png`
>   оновлено.
> - **Інтеграція:** `server/linux/install-gui.sh` і `run-gui.sh` тепер за замовчуванням
>   запускають Qt-версію (`--gtk` / `SDRSCAN_SERVER_GUI=gtk` — запасна GTK4);
>   `tools/make_distrib.py` (`fresh_linux_server_tarball`) пакує обидві
>   `sdrscan_server_gtk` і `sdrscan_server_qt` у `sdrscan-server-linux.tar.gz`
>   (перевірено: 64 записи, `run.sh`/`install.sh` 0755, розпаковане вікно
>   стартує); оновлено `README.md`, `THIRD-PARTY-NOTICES.md`, `docs/wiki/{Server,
>   Quick-Start,Home}.md`, `server/linux/README.md`; прев'ю:
>   `dist/linux-client-preview/server-qt-{overview,server,scan,devices,uvd,settings,log}.png`.
> - **WPF «Аналіз записів» → «ФІЛЬТРИ ЗВУКУ»:** панель приведена до вигляду Linux
>   Qt-клієнта: ширина 268 DIP, `Padding=0`, внутрішні поля 6/2/6/6 DIP; чекбокси —
>   `ThemedCheck` (темний Card2 15×15 із зеленою заливкою `Accent` і темною галочкою,
>   тепер і в Сканері) через implicit-стиль у ресурсах картки; горизонтальні слайдери
>   (STFT-гейт і 10 смуг EQ) — новий `DarkSlider` (темна колія 4 px, зелена
>   заповнена частина, круглий бігунок 14 px, висота 18 DIP); кнопки «Експорт копії…»
>   і «Скинути фільтри» — на всю ширину в 2 колонки; компактні відступи (щоб при
>   максимальному вікні 1536×834 DIP прокрутка не з'являлася: UIA
>   `VerticallyScrollable=False`, запас ~84 DIP навіть до завантаження WAV).
>   Збірка WPF: якщо `tools/build_windows.ps1` зависає на `dotnet restore` (мережа) —
>   `dotnet publish ... --no-restore` (obj/project.assets.json уже є). Перезібрано
>   `dist/windows/client-build/SdrScan.exe` і `dist/windows/SDRScan-Client-Setup.exe`,
>   оновлено `C:\Program Files\SDR Scan Client\SdrScan.exe`, клієнт перезапущено на
>   вкладці «Аналіз записів»; перевірено скріншотом
>   `C:\Users\Max\AppData\Local\Temp\opencode\wpf_analysis_noscroll.png`.

> **Linux-клиент на Qt 6 / PySide6 (2026-12-26).** Добавлен второй (основной)
> Linux-клиент `client/linux/sdrscan_qt/` на PySide6 / Qt 6 Widgets + QPainter +
> QtMultimedia, рядом с готовым GTK-клиентом (fallback): безрамковое тёмное окно
> (`startSystemMove()`/`startSystemResize()`, `QSizeGrip`, двойной клик по заголовку),
> вкладки «Сканер», «Спектр», «Пристрої», «UVD-декодер», «Аналіз записів»; заголовок
> с сервером/портом, `online`, `CPU · RAM · ↓ ↑` и Qt-«Диспетчер задач сервера»;
> Spectrum: VFO/полоса/порог/сплиттер, колесо (водоспад — зум, спектр — порог),
> шкала частот между панелями, оверлеи плитки/кандидатов, панель «ВИГЛЯД» 118 px;
> Scanner: профиль (включая «Пошук по смузі»), широкосмуговий скан, «Пропущені
> частоти…», «Фільтр запису…», ProScan, записи сервера/локальные (воспроизведение
> через `QMediaPlayer`, пауза/продовжити); Analysis: WAV/IQ, сплиттер, панели 118/268 px,
> фильтры/AGC/EQ/шум/экспорт/IQ-скан/демодуляция; Live-звук через `QAudioSink` +
> `live_filter`. Общие не-GUI модули берутся из `client/linux/sdrscan_gtk/`
> (`analysis.py`, `audio_filter.py`, `iq_api.py`, `local_iq.py`, `live_filter.py`,
> `span_menu.py`) и `shared/proscan.py`. Файлы: `main.py`, `qt_backend.py`,
> `qt_theme.py`, `qt_widgets.py`, `qt_spectrum.py`, `qt_scanner.py`, `qt_dialogs.py`,
> `qt_analysis.py`, `qt_players.py`, `assets/`, `install.sh`, `run.sh`,
> `sdrscan-qt.desktop`, `README.md`. Упаковка: `tools/make_distrib.py`
> (`fresh_linux_qt_client_tarball`, `--linux-qt-client-tar`), `tools/make_linux_packages.py`
> → `dist/linux/sdrscan-client-linux-qt.tar.gz` (в `Клієнт/Linux`), `release_notes.py`,
> `UPDATE_ASSET = "sdrscan-client-linux-qt.tar.gz"`. Документация: `docs/wiki/Clients.md`,
> `Home.md`, `Quick-Start.md`, `docs/ARCHITECTURE.md`, `tools/make_distrib.py`
> (README/START_HERE). Проверено на Windows с `qtvenv` (PySide6 6.12.1): запуск,
> подключение к mock-серверу `127.0.0.1:47641`, все вкладки, Spectrum (клик/VFO-драг,
> drag зума, splitter), Ignored/RecordFilter диалоги, TaskManager, WAV-анализ и
> воспроизведение, локальные/серверные записи, Live, отключение/переподключение,
> перетаскивание/максимизация окна, распакованный tarball; `py_compile` OK;
> `tests/test_linux_helpers.py` — 68 OK. Не проверялось: реальный Linux/X11/Wayland
> (apt-зависимости `install.sh`, Qt Wayland plugin, GStreamer нет — QtMultimedia
> использует FFmpeg), реальное железо SDR/IQ-запись и звук на Linux; GTK-клиент
> оставлен как запасной. Доработки по отзывам (2026-12-27): в заголовке блок
> сервер/порт/підключитись/online сдвинут к центру (stretch 1:3, отделён от
> индикатора CPU/RAM); в «Спектрі» убраны кнопки −0.5/+0.5 дБ и нижняя строка
> «Поріг SNR…» (порог рисуется на жёлтой линии в графике, график тянется до низа);
> панель «ВИГЛЯД» теперь на всю высоту страницы от уровня тулбара (как в WPF),
> размеры/отступы/слайдеры приведены к WPF maximized (24×68 DIP, светлый трек
> #bec2c4 и прямоугольный бегунок 18×11, заголовок 12px, поля 12 DIP, интервалы
> 5–8 DIP, combo 58×26/72×25 — контент занимает ~640 DIP из 724, как в WPF);
> вертикальные слайдеры в `#SidePanel` и `#analysisDisplayCard` — в стиле WPF;
> добавлен автоподключ к сохранённому серверу при старте (как в WPF
> `ToggleConnectionAsync(interactive:false)`). Проверено в максимизированном окне
> (1920×1042, DPR 1.25) рядом со снимком WPF-клиента в том же режиме.
> Вкладки «Пристрої» і «UVD-декодер» переведены на WPF-вёрстку: карточка-заголовок
> «Пристрої та розподіл роботи» с summary и пояснением ролей, карточки устройств
> (имя 13px, драйвер · id, цветной статус активности, «центр · смуга · Fs»; справа
> колонки 250/150 DIP: «Роль у мульти-SDR» — 4 варианта как в WPF, «Смуга (Fs), MS/s»
> — MS/s, выключена при ≤1 варианте/offline/UVD; пересборка только при смене ключа,
> activity/центр обновляются на месте; статусы «Роль приймача змінено…» / «Смугу
> приймача змінено на … MS/s»); UVD: карточка «UVD-декодер · 740 МГц» (статус, подсказка),
> строка колонок ЧАС/ТИП/ДАНІ/СИРИЙ КОД и таблица сообщений (time/type/details/raw,
> моно-шрифт, пересборка по (messages_total, top_id, count)). Добавлен необязательный
> `SDRSCAN_START_TAB=0..4` для стартовой вкладки (скриншоты/тесты).

> **Фильтр звука для живого прослушивания в «Спектре» (2026-12-23).**
> В верхнюю панель вкладки «Спектр» добавлен список «Фільтр звуку» (типово
> **Вимкнено**, выбор сохраняется в `settings.json`/`client.json`/SharedPreferences,
> ключ `live_filter`): Очищення мовлення (HP 120 Гц, LP 3700 Гц, адаптивный
> STFT-шумогейт 60 % + мягкий лимитер), полосы Голос/Авиа/FM и
> **Користувацький…** (вместо Wide; открывает тёмное окно настройки: пресет, HP/LP,
> notch 50/60, узкий notch, de-click, STFT-гейт с силой, AGC, 10-полосный эквалайзер;
> **все изменения применяются на лету без кнопки «Застосувати»**, кнопки «Скинути» /
> «Готово»; сохраняется в `live_filter_custom`; нормализация пика для Live не применяется).
> Исправлено по отзыву: тёмная тема окна (свой заголовок, читаемые поля ввода — раньше
> цифры обрезались шаблоном TextBox из MainWindow), «Користувацький…» по умолчанию
> **нейтральный** (ничего не меняет до настройки; старый сохранённый анализ-дефолт
> мигрирует в нейтральный), список Live без «Широкий». Проверено: Python 68 OK,
> WPF `--audiocheck` — OK (живое применение из диалога), GTK harness — OK, Android
> unit tests + assembleDebug — OK.
> Поток 16 кГц PCM16 обрабатывается на клиенте только для Live (биквады + потоковый
> WOLA-гейт с адаптивным профилем шума + потоковые de-click/AGC + лимитер;
> задержка ~24–32 мс); записи сервера и сканер не меняются. Файлы:
> `live_filter.py` + `live_filter_dialog.py` (Linux), `LiveFilter.cs` +
> `LiveFilterDialog.cs` (Windows), `LiveFilter.kt` + `LiveFilterDialog.kt` (Android
> + SdrService `ACTION_LIVE_FILTER`). Проверено: Python LiveFilterTests 4 OK
> (всего 67), C# LiveFilter (вкл. custom) побитово совпал с Python (maxdiff 0),
> WPF `--audiocheck` (7 режимов, off→speech, custom-диалог и custom-фильтр) — OK,
> GTK harness (custom: диалог, «Застосувати»/«Скасувати», сохранение, `_on_audio`)
> — OK, Android unit tests (AudioFilter 6 + LiveFilter 4) и assembleDebug — OK.
> На реальном Android-устройстве живой звук не проверялся.
>
> **Фильтры звука на вкладке «Аналіз записів» / «Аналіз» (2026-12-23).**
> Добавлены фильтры воспроизведения WAV на копии в памяти (оригиналы не изменяются):
> bypass A/B, DC removal, HP/LP 4-го порядка + пресеты (Широкий/Голос/Авиа/FM/Власний),
> notch 50/60 Гц с гармониками, узкий tone-notch (частота/Q), de-click, STFT-шумогейт
> с силой (мягко/средне/сильно) и профилем шума (авто из тихих кадров или «Запам’ятати шум»
> по выделенному фрагменту), AGC/нормализатор с мягким лимитером, нормализация пика −1 dBFS,
> 10-полосный эквалайзер ±12 дБ, индикатор клиппинга/лимитера, спектр «до/после», экспорт
> `*_filtered.wav` (оригинал защищён от перезаписи). Дефолт фильтров повторяет очистку
> тестовых записей (HP 120 Гц, LP 3700 Гц, шумогейт 60 % = alpha 2.2 / floor 0.06,
> нормализация −1 dBFS); добавлена кнопка «По колу» (loop) с сохранением состояния.
> Исправлено: автопрофиль шумогейта игнорирует кадры цифровой тишины/DC (бины 0–1),
> поэтому записи с нулями на краях (rec4) чистятся как офлайн-эталон rec4_clean:
> тихие кадры −41.6 дБ против −42.1 дБ у эталона; C#/Python parity 3.8e-14.
> Реализация: `client/linux/sdrscan_gtk/audio_filter.py`
> (NumPy + чистый Python fallback), `client/windows/SdrScan.Wpf/AudioFilter.cs`,
> `client/android/.../AudioFilter.kt`; UI: Windows/Linux Analysis tab (выделение мышью
> на графике + панель «Фільтри звуку»), Android новая вкладка «Аналіз» (`AnalysisTab.kt`).
> Настройки пишутся в `settings.json` / `client.json` / SharedPreferences (`audio_filter`).
> Проверено: `tests/test_linux_helpers.py` (AudioFilterTests 11 + все 62 OK),
> C# DSP сверен с Python (max diff <1e-14), `dotnet build` WPF + `--uicheck` и
> `--audiocheck records_cleaned/rec4_clean.wav` (AUDIOCHECK OK), GTK harness с реальным
> `rec4_clean.wav` (загрузка/фильтры/AGC/EQ/play/профиль шума/сброс), Android
> `assembleDebug` + `testDebugUnitTest` (AudioFilterTest 5 OK, точное совпадение с Python).
> Не проверялось: Android UI на реальном устройстве/эмуляторе, воспроизведение GTK
> через живой аудиовыход (playbin стартует), живой GUI Windows вручную (только аудиочек-харнесс).
>
> **HackRF One: поддержка на Windows, Linux и Android (2026-12-22).**
> Добавлен общий Python-backend `server/core/app/tuners/hackrf.py` (ctypes + libhackrf:
> `hackrf_device_list`, `hackrf_start_rx` callback в очередь, int8→complex64 /128,
> 2–20 MS/s, 1–6000 МГц, LNA 0–40 дБ шагом 8 + VGA 0–62 дБ шагом 2 через диапазон
> 0–50 дБ клиента, «Авто» = LNA 24 + VGA 24; bias tee off; IQ-запись через
> `_signed_to_cu8`). Синхронизировано в Android-копию. Discovery: PnP/sysfs
> `1d50:6089` (а также 604b/cc15), hot-add и waiting-слоты, явный backend
> `hackrf` (`run-hackrf.ps1` / `run-hackrf.sh`), конфиг/env `hackrf_serial`,
> `hackrf_sample_rate`, `SDRSCAN_HACKRF_*`. MultiDevice: usable 90 %, bounds
> 2–20 МГц, пресеты 2/4/8/10/12.5/16/20, IQ-запись разрешена.
> Windows: `tools/build_hackrf_windows.ps1` собирает `vendor/windows-hackrf/libhackrf.dll`
> (libhackrf 2026.01.3 + libusb 1.0.27 static + Win32 pthread shim; зависит только
> от KERNEL32), DLL кладётся инсталлятором рядом с сервером. Linux: нужны
> `libhackrf0` и `99-hackrf.rules`. Android: `libhackrfusb.so` для arm64-v8a/x86_64
> (исходники `android-usb/src/hackrf`, libusb с `SDRSCAN_HACKRF_USB_LIB` →
> `HACKRF_USB_FD`), Kotlin `UsbSdr` распознаёт 1d50:6089, передаёт fd, endpoint
> `hackrf 127.0.0.1:<port>`, `ServerBridge` задаёт `SDRSCAN_HACKRF_LIB`; один HackRF
> одновременно. Клиенты: меню «Огляд» 2–20 МГц (Windows/Linux/Android), серверный
> GUI Windows/Linux сохраняет `hackrf_*` и показывает HackRF в «Пристроях».
> Проверено наживо на HackRF One fw 2024.02.1 (serial …0464DC23671017): auto
> discovery, 2.4/4/8/10/12.5/16/20 MS/s, wfm/am, audio ratio ~0.9–1.0, спектр
> ~15 fps, RSSI −34 дБ / SNR 27 дБ на 103.9 МГц. Тесты 34 OK. Android: debug и
> release APK собраны; на реальном телефоне OTG не проверялось.

> **Мульти-SDR: вкладка «Пристрої», ролі та індивідуальні смуги (2026-12-22).**
> У `MultiDevice` додано `role` (`both`/`spectrum`/`scan`), `set_scanning()`,
> `set_device_config()`, `panorama_frame()`; коли сканер і спектр — різні приймачі,
> сканер ходить по профілю, а панорама будується з кешованих PSD спектр-приймача
> (`ScanEngine._emit_spectrum` бере `panorama_frame`, ~16 fps). `set_sample_rate`
> застосовується до panorama-групи; `set_bandwidth` під час сканування — до сканера.
> Нові WS-команда `device_config` (`id`, `role`, `sample_rate`), поля
> `work_role/activity/desired_rate/rate_choices` у `state.devices[]`, конфіг
> `device_roles`/`device_rates`. Клієнти Windows (нова вкладка «Пристрої» + комбі
> роль/смуга), Linux GTK і Android отримали відповідні вкладки; протокол і довідка
> оновлені. Наживо перевірено Fobos=spectrum + RTL-SDR=scan: RTL сканує частоти
> профілю, Fobos безперервно віддає панораму 16 МГц на 103.899 МГц, activity
> `scanning`/`spectrum` у стані; тести `tests/test_linux_helpers.py` — 27 OK.

> **Виправлено: перемикання модуляції на льоту (2026-12-22).** Вибір режиму в списку
> клієнта раніше надсилав лише `bandwidth` і не змінював `current_mode` сервера — треба
> було ще раз тиснути «Налаштувати». Додано WS-команду `mode` і `ScanEngine.set_mode()`:
> змінює модуляцію без зміни частоти/зсуву VFO, перезапускає `_listen` з новим режимом
> (у т.ч. для Fobos). Клієнти Windows, Linux GTK і Android надсилають `mode` одразу при
> виборі в списку; синхронізовано Android-сервер, `PROTOCOL.md`, довідку. Перевірено
> наживо на Fobos: `nfm/am/wfm/usb/lsb` перемикаються, аудіо та спектр змінюються.

> **Виправлено: RF gain «Авто» для Fobos (2026-12-22).** `_gain_codes(None)` повертав
> `(0, 16)` (LNA 0 дБ + VGA код 16); на fw 3.0.2 це давало лише ~18 дБ і виглядало як
> відсутність сигналу. Тепер «Авто» = `(3, 8)` — LNA +33 дБ + VGA +16 дБ (~49 дБ), як
> верхній край повзунка 50 дБ. Виправлено в `server/core/app/tuners/fobos.py` і синхронно
> в Android-копії; тест `test_gain_mapping_uses_lna_and_vga_steps` оновлено. Перевірено
> наживо на Fobos rev 3.0.0 / fw 3.0.2: авто дає RSSI близько −26 дБ замість −55 дБ.

> **Нативный Android-сервер: добавлена поддержка RigExpert Fobos SDR (2026-12-22).**
> В `server/android-app` встроен `libfobosusb.so` (сборка libusb 1.0.27 из
> `android-usb/src/libusb-1.0.27` для обеих ABI) с частным env `FOBOS_USB_FD`.
> Kotlin `UsbSdr` распознаёт `16d0:132e`, просит USB-разрешение, открывает устройство,
> пишет `fobos 127.0.0.1:<port>` в `rtl_endpoints.txt` и передаёт fd; `ServerBridge`
> выставляет `SDRSCAN_FOBOS_LIBUSB` до `Python.start()`. Python-ядро Android обновлено
> всеми правками Fobos (асинхронный USB, быстрый DSP/дециматор, переключение ставок,
> стабильный водопад, IQ-запись), сохранена совместимость pydantic v1. Одновременно
> поддерживается один Fobos; RTL-SDR/SDRplay работают как раньше.
> Проверено: Gradle `assembleDebug`/`assembleRelease` (release подписан), содержимое
> APK (libfobosusb.so для arm64-v8a/x86_64, актуальные Python-файлы), импорт Python
> и разбор endpoint `fobos`. **На реальном телефоне/эмуляторе с OTG Fobos не
> проверялся** — это остаётся главным непроверенным пунктом. Документация обновлена:
> `README.md`, `server/android/README.md`, `docs/wiki/{Server,Quick-Start,Spectrum-and-IQ}.md`,
> `docs/help/src/{server-android,quickstart}.html`, `tools/make_distrib.py`.

> **???? ??? ? ????????? ?? Fobos 50 MS/s ? ?????????? (2026-12-22).** ?????? ???? ???:
> 1) ?????????? `libusb_bulk_transfer` (???? 256-?? URB) ??????? ?????? ~40 MS/s ?? 50;
>    ??????? ?? 16 ??????????? transfer'?? (`libusb_alloc_transfer`/`submit_transfer`/
>    `handle_events_timeout_completed`) ? ????? ??????? ??? ??????????? ? Python;
> 2) ????????? 50 MS/s ?? ???????? ?? ??????? (??????????? + ????????? + ??????),
>    ? ?????? ????????? ?????. ???????:
>    - ??????? raw?float (?????/????/subtract, DC ?? ???????), ??????? 1/8192
>      ??????? ?? ????? ??????????, PSD ????????? power scale;
>    - ??????????????? ????????? ? ??????????? FIR ? BLAS block FIR; VFO offset
>      ????? ? ??????????? ???????????? ?????? ??????? + ?????????? ???????;
>    - `_mix_iq` ? ????? ??????? ???; `_base_tail` ??? ??????????? ?????-?????????
>      (?????? ???????? ~0.5% ??????? ?? ???????? ??????);
>    - `OPENBLAS_NUM_THREADS/OMP/MKL=1` ? `app/main.py` ?? ??????? numpy;
>    - Linux GTK Player: queue 350 ?? + prefill 120 ?? ?????? (jitter buffer).
>    ????? ???????? (frozen Windows server + Linux GTK client): 50/25/8 MS/s,
>    offset 0/-5/-20/+15 ??? ? WS audio ratio 0.999?1.003, gap median 10.5 ??,
>    ????? ???????????; IQ-?????? 50 MS/s ????????? (cu8-???? ?????????).
>    ?????: `tests/test_linux_helpers.py` ? 25 OK, `py_compile`/`pyflakes` OK.
>    ??????????? Windows server installer ? Linux tarballs, `???????????/`
>    ????????, ????????????? ????? ? `C:\Program Files\SDR Scan Server` ?????????.
> ?????????? (???????????? ??????? ?????????????): ???????? USB-?????? ?????
> ?????? 0, ? `ctypes.c_void_p` ?????????? ??? 0 `None`, ??????? callback ?????
> transfer 0: `_stop_reader` ?????? ??? ???? join 2 ? (?? ????? ???????? ???
> ????????????), ?? ?????????? ?????? transfer'?/????? ? ??? 50?40 ??????? ???
> ?????. ?????? `user_data = index + 1`, `read/skip/drain` ? `set_sample_rate`
> ????????????? `asyncio.Lock`, ? `MultiDevice.set_sample_rate` ????? `io_lock`.
> ?????????: 8?10?12.5?16?20?25?32?40?50 ? 50?40 ????????????? ?? 0.06?0.14 ?,
> ??????-???? 19 ???????????? ??? ??????, ????? 40 ??? ????? ratio 0.998.
> ?????????? (???????? ????????): ?????? ?????? ????? ??? ?????????? ?? ???????,
> ??????? ?? 50 ??? ???? ??? 10.5 ?? (95 ?????/?), ? ?? 8 ??? 65 ?? (15 ?????/?) ?
> ??????? ????????? ????????? ? ?????? ??????. ?????? ?????? USB-????????
> ??????????? ??? ??????? (?13 ??, 13..81 ???-???????), ? ??????/???????
> ???????????? ?????? 5-? ????: ~66 ??/???? (~15 fps) ?? 8/10/25/40/50 ???.
> ????? ??-???????? ???? ?????? ???? (~75 fps). ?????????: 8/10/25/50 ??? ?
> spectrum_fps 14.96?15.33, audio ratio 0.997?1.001, ???????????? 0.06?0.07 ?.
> ?????: 26 OK.

> **Поддержка RigExpert Fobos SDR (2026-12-22, проверено на реальном Hw rev 3.0.0 / fw 3.0.2).**
> Реализовано в общем Python-ядре (`server/core/app/tuners/fobos.py`) через `ctypes` +
> `libusb-1.0` (agile-протокол USB `16d0:132e`: vendor commands + bulk `0x81`, 14-бит IQ).
> - Ревізії 2.x/3.x (8–50 MS/s, 50 МГц–6 ГГц) і 4.x / Fobos PRO (8–64 MS/s, 50 МГц–8.8 ГГц);
>   нужна agile-прошивка (`bcdDevice 0x0101`), стоковая показывается как «очікування».
> - Автовыявление (`auto`), ручной backend `fobos` (`run-fobos.sh` / `run-fobos.ps1`),
>   hot-plug по PnP/sysfs, `config.json`: `fobos_serial`, `fobos_sample_rate`; env
>   `SDRSCAN_FOBOS_SERIAL/SAMPLE_RATE/LIBUSB`. RF gain клиента 0…50 дБ → LNA 0/16/33 дБ +
>   VGA шагом 2 дБ. Для автопоиска не открываем libusb-хендлы каждые 2 с (иначе старый
>   `libusb-1.0.dll` падал с assertion `refcnt >= 2` при активном стриме) — сначала
>   дешёвый PnP/sysfs count, libusb-перечисление только при росте числа устройств.
> - Клиенты всех платформ: в меню «Огляд» добавлены частоты Fobos 8/10/12.5/16/20/25/32/40/50
>   (и 64) МГц; ручной ввод частоты расширен до 9000 МГц; серверные модели профиля и
>   `ScanEngine` — до 9 ГГц. Демодулятор `rtltcp.py` ищет точный коэффициент децимации
>   (8 МГц → 320 кГц → 16 кГц и т.п.) для всех высоких частот Fobos.
> - Windows: `libusb-1.0.dll` уже в инсталляторе; нужен WinUSB (Zadig/официальный драйвер).
>   Linux: `libusb-1.0-0` + `server/linux/99-fobos-sdr.rules`.
> - Нативный Android-сервер (APK): встроен `libfobosusb.so` (libusb 1.0.27 с частным
>   `FOBOS_USB_FD`), Kotlin `UsbSdr` открывает `16d0:132e` через OTG и передаёт fd,
>   `ServerBridge` задаёт `SDRSCAN_FOBOS_LIBUSB` до старта Python, Python-ядро Android
>   синхронизировано со всеми правками DSP/ставок/водопада; одновременно один Fobos.
>   Termux `server/android/run-fobos.sh` остаётся запасным вариантом. На реальном
>   Android-устройстве Fobos ещё не проверялся (только сборка/импорт/логика).
> - Живая проверка на этой машине: реальный поток 8 МГц, спектр/водопад, демодуляция,
>   смена частоты дискретизации 8/10/25/50 МГц, gain, сканирование профиля (SNR),
>   `SDRSCAN` API, Linux GTK-клиент с Fobos-сервером; собран и проверен frozen
>   `dist/windows/build/sdrscan-server.exe` (PyInstaller + libusb). `py_compile`,
>   `pyflakes` (новые/изменённые файлы), `tests/test_linux_helpers.py` — 23 теста OK
>   (добавлены 5 Fobos-тестов). Пересобраны Windows installers, Linux tarballs,
>   Android client APK (debug, актуальный) и `Дистрибутив/`.
> - Исправлено после живого теста: выбор 10/25/50 МГц в «Огляд» не менял 8 МГц, потому
>   что `ScanEngine.set_sample_rate` сверялся с `MultiDevice.info.max_sample_rate`,
>   который для multi равен текущей ширине панорамы (8 МГц). Добавлен
>   `MultiDevice.sample_rate_limit()` (сумма аппаратных максимумов подключённых
>   приёмников), проверка в `ScanEngine` использует его. Вживую проверены 10, 25 и
>   50 МГц (state/device sample_rate и спектр в клиенте меняются на 10/25/50 МГц).
> - Ограничение: нативный Android-сервер (APK) и нативный Android-клиент не запускались
>   на устройстве; Android-клиент только пересобран Gradle. Реальный Debian-прогон
>   (`LINUX_VERIFY.md`, раздел 4) остаётся обязательным.

> **Интерфейс GTK4 под Windows — сделано и проверено вживую (2026-12-22, Windows + MSYS2
> UCRT64 GTK 4.24.2).** Клиент и окно сервера перестроены под вид Windows-приложений;
> проверка шла на этой Windows-машине через MSYS2 GTK4 (не на Debian). Версия остаётся
> `0.2.5a`, изменения закоммичены локально поверх `27f54fc`, push/релиз не делались.
> - **Клиент:** тёмная тема с карточками; в шапке логотип, 3 вкладки **Сканер / Спектр /
>   Аналіз записів**, поля сервера/порта, подключение, `online/offline`, «Оновлення».
>   В «Сканері» карточка состояния/управления, кнопка **▸ Налаштування частот** —
>   раскрывает «Профіль сканування» вместо карточек записей (колонки выровнены:
>   чекбокс/тип/частота/режим/назва/⋮, подзаголовок, действия, полосы по режимам,
>   пороги, «Застосувати»); в свёрнутом виде — карточки **ЗАПИСИ (СЕРВЕР)** и
>   **ЛОКАЛЬНІ ЗАПИСИ**. В «Спектрі» — компактный верхний рядок и правая вертикальная
>   панель **ВИГЛЯД** на всю высоту (зум/контраст/сдвиг/RF gain, усреднение, «Рівний
>   шум», авто/сброс). В «Аналізі записів» — верхние рядки WAV/IQ/менеджер/папка IQ,
>   демодуляция, слева графики/инфо/плеер, справа панель **ВИГЛЯД** на всю высоту.
>   Проверено вживую: подключение к mock, сканирование/частота, спектр/водопад,
>   переключение вкладок, профиль, WAV (открытие/графики), IQ (cu8, демодуляция),
>   multi-SDR сервер (48493): «Огляд» `3.78 МГц (мульти, 25 %)`, меню 0/10/25/50 %.
> - **Сервер GTK4:** тёмная тема и карточки; шапка с логотипом/статусом «працює» и
>   «Оновлення»; вкладки «Сервер» (слева управление, карточка сигнала, клиенты, адреса;
>   справа журнал), «Сканування» (состояние + профиль + ProScan), «Пристрої»,
>   «Налаштування» (карточки: сеть, источник/демо, RTL-SDR/rtl_tcp, записи и папки,
>   запуск). Проверено вживую: авто-старт ядра, старт/стоп, все 4 вкладки, журнал,
>   адреса, устройства, настройки. `SDRSCAN_SERVER_PYTHON` позволяет указать Python
>   ядра; на Windows-тесте использовался `server/windows/.venv/Scripts/python.exe`.
> - **Тесты:** `py_compile` и `pyflakes` — чисто; `tests/test_linux_helpers.py` — OK;
>   `py_compile`/импорт GTK на MSYS2. Реальная проверка на Debian (`LINUX_VERIFY.md`,
>   раздел 4) всё ещё нужна; реального RTL-SDR/SDRplay на этой машине нет (mock +
>   fake `rtl_tcp`). Тестовые процессы после проверки остановлены.
> - **Документация:** обновлены `client/linux/sdrscan_gtk/README.md`,
>   `server/linux/README.md`, `docs/help/src/client-linux.html` (3 вкладки, профиль/
>   записи в «Сканері», панель «ВИГЛЯД»), `docs/wiki/{Clients,Quick-Start}.md`,
>   `LINUX_VERIFY.md`. Пересобрать `Дистрибутив/` (`tools/make_distrib.py`) и docs
>   (`tools/build_docs.py`) перед выдачей.
>
> **Осторожно с temp-тестами:** для запуска GTK из PowerShell использовались
> `PATH=C:\msys64\ucrt64\bin;...`, `XDG_DATA_DIRS=C:\msys64\ucrt64\share;C:\msys64\usr\share`,
> `SDRSCAN_CLIENT_DATA`/`SDRSCAN_CLIENT_CONFIG` (клиент), `SDRSCAN_CONFIG`/`SDRSCAN_STATE`/
> `SDRSCAN_GUI_HOME` (сервер), без подмены `HOME` (иначе GTK зависает). Окно клиента
> запускалось `C:\msys64\ucrt64\bin\pythonw.exe app.py`; сервер — `python.exe -u
> app.py` скрыто с логами. Временные данные остались в
> `C:\Users\Max\AppData\Local\Temp\opencode\...` (не в репозитории).

> **Linux/Debian — проверка уже выполнена (2026-12-21).** Результаты, исправления
> и оставшиеся пункты — в разделе «Linux/Debian — результаты проверки» ниже.
> Чек-лист `LINUX_VERIFY.md` пройден не полностью: реальный RTL-SDR не проверен
> (донгла нет), клиентский `install.sh` не запускался, есть аппаратный power overload
> RSP1. Подробный чек-лист и команды — в `LINUX_VERIFY.md` в корне проекта (копия
> лежит также в `Дистрибутив/LINUX_VERIFY.md`). Локальные коммиты, которых нет на
> GitHub: `8bbc2a6`, `851a61d`, `d425c44`, `2b9e5d9`, `55b6bce`, `1a0573a`,
> `6db7e41` (`origin/main` = `671460b`); на Linux нужна копия проекта с ними.

## Linux parity 0.2.5a — сервер GTK4 и клиент (2026-12-21, Windows-сессия)

**Запрос пользователя:** перенести на Linux-версии сервера и клиента весь
функционал, который есть в Windows (Linux-клиент выглядел как 0.1.0 и не имел
анализа записей, IQ, ProScan, обновлённого спектра и т.д.). Реализовано на
Windows-машине; живой GTK4-прогон здесь невозможен (нет Linux/GTK), нужна
проверка по новому разделу 4 в `LINUX_VERIFY.md` на Debian-сессии.

**Что добавлено/изменено (закоммичено локально `6db7e41`, не запушено):**
- `shared/proscan.py` — Python-порт `shared/ProScanList.cs` (CSV/HTML импорт,
  экспорт, разворот диапазонов, дедупликация, `guess_mode`), используется
  Linux-клиентом и окном сервера.
- `client/linux/sdrscan_gtk/`:
  - `analysis.py` — WAV PCM16 (моно/стерео), осциллограмма, спектрограмма
    (NumPy-ускорение + чистый Python fallback), LUT/палитра, форматирование;
  - `iq_api.py` — REST-клиент IQ (`/api/iq/...`), форматтеры IQ-записей/сигналов;
  - `players.py` — `FilePlayer` (playbin: play/seek/pause/volume/position/EOS)
    и `StreamPlayer` (appsrc PCM16 16 кГц + `volume`);
  - `analysis_tab.py` — вкладка «Аналіз записів»: WAV (осциллограмма,
    спектрограмма, зум/контраст/сдвиг/громкость, FFT 256–2048, воспроизведение/
    стоп, клик/перетаскивание курсора) и IQ (панорама, водопад, VFO/полоса/время,
    демодуляция AM/NFM/WFM/USB/LSB с потоковым воспроизведением, перемотка,
    сканирование файла, менеджер IQ-записей, папка IQ, загрузка файла на сервер);
  - `local_iq.py` — копия `server/core/app/iq.py` + `open_local_iq()` для
    локального офлайн-анализа IQ без сервера (нужен `python3-numpy`; при
    отсутствии numpy — понятное сообщение, при подключённом сервере файл
    загружается на сервер, как в Windows);
  - `app.py` — клиент с паритетом функций Windows и интерфейсом под Windows:
    тёмная тема с карточками, 3 вкладки (**Сканер / Спектр / Аналіз записів**),
    в «Сканері» — состояние/RSSI/SNR, шаг ▲/▼ с запоминанием, ручной запис,
    раскрывающаяся кнопкой **▸ Налаштування частот** панель профиля (заменяет
    карточки записей: сервер и локальные записи с синхронизацией, паузой,
    сохранением, папкой, удалением/очисткой) — ProScan импорт/экспорт/очистка,
    макс. запись, полосы по режимам; в «Спектре» — компактный рядок настройки
    (частота/шаг/режим/полоса/«Записати IQ»/FFT/«Огляд»), панорама+VFO/полоса/
    порог, шкала частот, клик/перетаскивание и правая вертикальная панель
    **ВИГЛЯД** на всю высоту (зум/контраст/сдвиг/RF gain/усреднение/шум/авто/
    сброс); в «Аналізі записів» — верхние рядки WAV/IQ/менеджер/папка IQ,
    демодуляция, правая панель **ВИГЛЯД** на всю высоту;
  - `install.sh` — добавлены `python3-numpy` и `gstreamer1.0-plugins-base`.
- `server/linux/sdrscan_server_gtk/` — новое нативное окно сервера GTK4 в тёмной
  теме с карточками как в Windows: шапка с логотипом/статусом и «Оновлення»;
  вкладки «Сервер» (слева карточка управления/сигнала/клиентов/адресов, справа
  карточка журнала), «Сканування» (состояние + профиль + ProScan импорт/экспорт/
  очистка; при запущенном сервере — `POST /api/profile`, при остановленном —
  `data/profile.json`), «Пристрої» (список SDR, статус/роль/центр/полоса),
  «Налаштування» (карточки: сеть, источник/явный демо-режим, `rtl_tcp`
  порт/усиление/перекрытие, записи и папки данных/IQ, автозапуск приложения и
  при входе в систему; сохранение `config.json` без потери ключей ядра,
  проверка обновлений). `logic.py` — чистые функции (конфиг, профиль, устройства,
  IP-адреса); `run.sh`/`install.sh`, `.desktop`, иконка, README.
- `server/linux/run-gui.sh`, `install-gui.sh` — обёртки в `linux/`.
- `tools/make_distrib.py` — Linux-архивы теперь включают `sdrscan_server_gtk/`
  и `common/proscan.py` (клиент и сервер); исправлено исключение `.venv/` и
  скрытых файлов из клиентского архива (раньше `.venv` попадал в tar).
- `.github/workflows/build.yml` — `py_compile` всех новых модулей + запуск
  `tests/test_linux_helpers.py` в Linux-job.
- `tests/test_linux_helpers.py` — 18 юнит-тестов (ProScan, WAV/спектрограмма
  NumPy vs Python, IQ REST на локальном HTTP-сервере, локальный IQ-движок,
  логика окна сервера). Локально: `Ran 18 tests ... OK` (Python 3.14 venv
  `server/windows/.venv`, numpy 2.5.5), `pyflakes` — 0 замечаний.
- Документация: `README.md`, `client/linux/sdrscan_gtk/README.md`,
  `server/linux/README.md`, `server/linux/sdrscan_server_gtk/README.md`,
  `docs/help/src/{client-linux,server-linux,description,quickstart}.html`,
  `docs/wiki/{Clients,Server,Quick-Start,Reference-and-Troubleshooting}.md`,
  `tools/make_distrib.py` README-тексты, `LINUX_VERIFY.md` (новый раздел 4).
- `tools/make_linux_packages.py` проверен: server tar 216 КБ (43 записи),
  client tar 130 КБ (16 записей); режимы `.sh` = 755.
- `Дистрибутив/` пересобран (`tools/make_distrib.py --skip-docs` с имеющимися
  Windows/Android артефактами), документация пересобрана `tools/build_docs.py`
  (PDF/CHM обновлены из `docs/help/src`), `LINUX_VERIFY.md` скопирован обратно.
- Дополнительно проверена интеграция `iq_api.py`/`local_iq.py` с реальным
  ядром сервера (mock, временные каталоги): upload → spectrum/waterfall/audio/
  scan → close; локальный движок даёт тот же пик; запись IQ на mock ожидаемо
  возвращает 400 «лише з одним підключеним RTL-SDR або SDRplay».

**Что осталось / риски:**
- Живой запуск нового GTK4-кода (вкладка анализа, жесты, `FilePlayer`/
  `StreamPlayer`, окно сервера) не выполнялся — только `py_compile`, `pyflakes`,
  AST-проверки и юнит-тесты чистых модулей. Прогнать раздел 4 `LINUX_VERIFY.md`
  на Debian/Xvfb; особое внимание `Gtk.GestureDrag`, `playbin.query_position`/
  `pop_filtered`, `volume` в пайплайне, `Gtk.FileChooserDialog` и
  `Gtk.Window.get_focus`.
- `local_iq.py` — синхронная копия `server/core/app/iq.py`; при правках DSP
  синхронизировать оба файла (или вынести в общий модуль).
- Push/релиз не выполнялись (по договорённости).

## Linux/Debian — результаты проверки (2026-12-21)

**Состояние git:** ветка `main`, версия `0.2.5a`, HEAD `55b6bce` (локальный коммит,
не запушен) поверх `2b9e5d9`. Следующий коммит — обновление этого HANDOFF.
Push/релиз не делались.

**Окружение:** Debian forky/sid, kernel 7.2.5-x64v3-xanmod1, Python 3.14.11,
GTK 4.24.1, PyGObject 3.58.1, websockets 17.4, fastapi 0.168.4, uvicorn 0.58.0,
numpy 2.5.5. Установлены apt: `python3.14-venv`, `xvfb`, `xdotool` (sudo).
Клиентский venv создан вручную: `python3 -m venv --system-site-packages .venv` +
`pip install websockets` (без `install.sh`, чтобы не трогать `~/.local/...`).
Серверный venv — `server/linux/install.sh` (создал `.venv`).

**SDRplay API:** установлен официальный Linux API 3.15.2 из
`/tmp/opencode/SDRplay_RSP_API-Linux-3.15.2.run` (интерактив пройден pty-скриптом):
`/usr/local/lib/libsdrplay_api.so.3.15`, `/opt/sdrplay_api/sdrplay_apiService`,
udev rules, systemd `sdrplay.service` active. `lsusb`: `1df7:2500 SDRplay RSP1`.
Ссылка `libsdrplay_api.so.3 -> .so.3.15`.

**Сервер (изолированные temp-каталоги, рабочие данные не трогались):**
- mock (порт 48391, `SDRSCAN_CONFIG/DATA/STATE/HOME` в `mktemp`): `install.sh` OK;
  `/api/health` -> `ok:true, backend:"mock", connected:true`; `/api/status`,
  `/api/sdrs`, `/api/profile` OK; `/` -> 410, `/docs` -> 404. `server/tests/smoke_test.py`
  против mock: `OK` (audio frames 51, signal_end 1, recordings 1).
- WS mock: `hello`, `state`, `spectrum` (1024 байта base64), `audio` + бинарные PCM;
  команды `tune`, `sample_rate` (1024k<->2400k), `spectrum_config` (fft 2048, avg 12),
  `bandwidth`, `noise_gate`; неизвестный `type` -> `warn`; `multi_overlap` на 1 приёмнике игнорируется.
- multi-rtltcp (порт 48392, fake `rtl_tcp` на 12341/12342, `SDRSCAN_RTL_TCP_ENDPOINTS`):
  2 SDR, `span_choices` 0/10/25/50 % -> 4.32/4.10/3.78/3.24 МГц.
- auto до установки API: RSP найден, API отсутствует -> `state:"error"`, `connected:false`,
  `"SDRplay API not installed"`, mock не включается.
- auto после установки API (порт 48395):
  - при занятом RSP (другой сервер держит устройство) -> `auto: detected 1 SDRplay RSP
    (1 busy/unavailable, will keep retrying)`, `connected:false`/waiting, в демо НЕ падает;
  - при свободном RSP -> `connected to SDRplay API 3.15: SDRplay RSP 0000000001`,
    `backend:"multi"`, `device.name:"1 SDR: SDRplay RSP 0000000001"`, `connected:true`.
- `run-sdrplay.sh` (порт 48394, `backend=sdrplay`): `SDRplay RSP 0000000001 (2.4 MS/s)`;
  WS: spectrum 1024, audio-кадры; `sample_rate` 3.2M/2.0M/2.4M OK; `gain` 20/auto OK.
- Симуляция Linux-тарбола (`sdrscan-server-linux/{config.json,core,linux,requirements.txt}`):
  config/data/state создаются внутри `sdrscan-server-linux/`, а не в родительской папке.

**Клиент GTK4 (Xvfb :99, harness в `/tmp/opencode/gtk_harness*.py`; скриншоты в
`/tmp/opencode/shots` — `/tmp` может пропасть после перезагрузки):**
- mock (48391): окно 900x720, online, спектр 2048 точек, водопад растёт, audio-кадры идут;
  меню «Огляд» для 1 приёмника — 7 частот 240к–3.2М; `Gtk.StringList.new`/`set_model` работают;
  ручной «Відключитись» -> «відключено», без реконнекта; kill сервера -> «перепідключення…»,
  после рестарта авто-восстановление online; GStreamer-ошибок нет.
- multi (48392): 2 приёмника, меню 4 пункта 0/10/25/50 %; выбор 50 % -> сервер
  `multi_overlap_percent=50`, `span=3.24M`; 0 % -> `0`, `4.32M`; FFT 1024->2048; tune
  через UI `101.5 MHz wfm`; ошибок нет.
- реальный RSP1 (48394, клиент запущен от пользователя `max` с
  `XDG_RUNTIME_DIR=/run/user/1000 DISPLAY=:99 GDK_BACKEND=x11`, чтобы был PipeWire):
  online, driver `sdrplay`, меню «Огляд» `2 / 2.4 / 3.2 МГц`; выбор 3.2M -> сервер
  `sample_rate=3200000`, 2.0M -> `2000000`; tune 103.9 MHz WFM -> сервер `freq=103900000`,
  `rssi≈-66`, `snr≈10.7`; спектр 1024, водопад 160 строк; **Live-аудио**: `player_state
  "playing"`, в PipeWire появился sink-input `s16le 1кан. 16000Гц`, ошибок GStreamer
  нет. Скриншоты `20_rsp_online.png`, `21_rsp_live.png`, `22_rsp_tuned.png`.
  Примечание: скриншоты из-под `max` снимал root-наблюдатель через trigger-файл
  (Xvfb root grab работает только от root).

**Найденные баги и исправления (коммит `55b6bce`):**
1. `client/linux/sdrscan_gtk/app.py` (`Player`):
   - симптом: при включении Live GStreamer падал в `paused` с ошибкой
     `Filter caps do not completely specify the output format` (не указан `layout`),
     звука не было;
   - исправлено: caps перенесены в `appsrc` с `layout=interleaved`, добавлен `queue`
     перед `autoaudiosink` (убрано предупреждение «please add queues»);
   - исправлена длительность буфера: было `len(pcm)/32 * SECOND` (в 1000 раз больше),
     стало `len(pcm) * (SECOND // 32000)` (PCM16 mono 16 kHz = 32000 байт/с).
2. `server/core/app/tuners/sdrplay.py` (и синхронно
   `server/android-app/app/src/main/python/app/tuners/sdrplay.py`), `SdrplayDevice.read`:
   - симптом: при смене `sample_rate` (например 2.4M -> 3.2M) во время ожидания
     колбэка API приходил блок старого размера, затем broadcast error numpy;
   - исправлено: блоки неверной длины отбрасываются до совпадения с `_block_samples`,
     `n = len(ib) // 2`, пустой поток -> `ConnectionError`.
3. `server/core/app/config.py` (и Android-копия):
   - `BASE_DIR = SERVER_DIR` вместо `PROJECT_DIR` для не-frozen запуска;
   - причина: `run.sh`/документация/`server/config.json` и Linux-тарбол ожидают
     настройки/данные рядом с сервером (`server/` в репозитории, `sdrscan-server-linux/`
     в тарболе), а раньше по умолчанию брались из родительской папки.
4. `server/linux/run.sh`: печать `Settings:` учитывает `SDRSCAN_CONFIG`.
5. `server/linux/README.md`: убраны устаревшие `D:\sdrscan\data` и текст про fallback mock;
   описано фактическое поведение (mock только если физических SDR нет; при найденном,
   но занятом/недоступном SDR — ожидание и ретраи) и пути config/data/state.

**Оставшиеся проблемы / что проверить во второй сессии:**
- **RSP1: периодический `SDRplay power overload notification`** (наблюдалось примерно
  через 17 с после подключения и позже ~через 3 мин во время smoke-test): сервер пишет
  `SDR connection lost (SDRplay stream timeout); reconnecting` и автоматически
  восстанавливается после `SDR connection restored`; во время overload устройство
  недоступно (в smoke-test на RSP из-за этого пришёл 1 audio frame и упал assert на
  recording — это следствие overload, не регрессия). Вероятно питание USB/кабель/порт;
  проверить с powered USB hub / другим портом. Код не менялся.
- **Реальный RTL-SDR не проверен:** в `lsusb` сейчас только `1df7:2500` (RTL2832U
  раньше мелькал в dmesg, сейчас отсутствует), `rtl_tcp` не установлен (пакет `rtl-sdr`
  не ставился). Проверена только multi-панорама на двух fake `rtl_tcp`.
  Для проверки: `sudo apt install rtl-sdr`, `lsusb | grep 0bda`, `usermod -aG plugdev $USER`,
  `./run.sh` с temp env, `./run.sh` должен сам поднять `rtl_tcp`.
- **`client/linux/sdrscan_gtk/install.sh` не запускался** (venv создан вручную, чтобы не
  трогать `~/.local/share/icons|applications`); проверить его в чистом окружении/VM.
- После перезагрузки временные процессы/каталоги (`/tmp/opencode`, `/tmp/sdrscan-*`,
  `Xvfb :99`, fake rtl_tcp) могут исчезнуть — это нормально; SDRplay API и systemd
  `sdrplay.service` установлены в систему. Рабочие данные проекта не менялись.
- Push/релиз не делались (по правилам — только по запросу). В `main` локально:
  `55b6bce` (исправления + README), следующий коммит — этот HANDOFF.

**Полезные команды/скрипты из сессии (в `/tmp/opencode`, могут не пережить reboot):**
- `start_mock.sh`, `start_multi.sh`, `start_sdrplay.sh`, `start_auto.sh`; harness
  `gtk_harness.py` (mock), `gtk_harness2.py` (multi), `gtk_harness3.py` (RSP + live).
- Проверка WS/API: `ws_test.py`, `ws_ctl_test.py`, `ws_rate_test.py`, `rsp_ws_test.py`.
- Фейковые rtl_tcp: `fake_rtl_tcp.py`.

## Что уже сделано (в этой рабочей копии)

### Windows-сервер и Windows-клиент
- Горячее подключение RTL-SDR/SDRplay, мульти-SDR склейка, выбор перекрытия
  `0/10/25/50 %`, меню «Огляд» (обычные частоты для одного приёмника, перекрытие для
  2+, один пункт для 3/5/… приёмников), автопереподключение каждые 5 с, очистка
  залипшей ошибки, исправление «рваного» звука при недоступном втором приёмнике,
  перезапуск службы SDRplayAPIService и installer recovery actions — уже были в
  коммитах до `85acff1` (`2a9f8c3`, `e1a13e2`, `5cb6569`, `85acff1`).
- В этой итерации код Windows-сервера/клиента не менялся; установщики в
  `dist\windows\` и `Дистрибутив\` от предыдущей сборки актуальны.

### Linux-клиент (`client/linux/sdrscan_gtk/`)
- `app.py`:
  - `Backend` теперь автоматически переподключается каждые 5 с после обрыва/ошибки
    (`RECONNECT_DELAY=5`, `CONNECT_TIMEOUT=5`, ping 10 с / timeout 5 с), generation-защита
    от старых сокетов; ручное «Відключитись» отключает автопереподключение.
  - `/ws` сообщения: `_closed`, `_error`, `_reconnecting`; при `_closed` сохраняется
    частичная запись; при нормальном `state`/`hello` очищается залипшая ошибка.
  - Меню «Огляд» — `Gtk.DropDown` вместо циклической кнопки. Для одного приёмника
    обычные частоты дискретизации, для 2+ — перекрытие 0/10/25/50 %, для 3/5/… — один
    пункт `6.48 МГц (мульти, 3 SDR)`, при 0 подключённых — «очікування SDR».
  - Выбор перекрытия отправляет `{"type":"multi_overlap","percent":...}`, выбор частоты —
    `sample_rate`; топология/ширина синхронизируются из `state` (`devices`,
    `connected_devices`, `multi_overlap_percent`, `span_choices`).
- `span_menu.py` — новый чистый модуль (без GTK) с `build_span_options(...)`;
  правила совпадают с Windows/Android-клиентами. Упакован в Linux tar.gz автоматически
  (`tools/make_distrib.py` включает все `.py` из `sdrscan_gtk`).

### Android-клиент (`client/android/`)
- `SdrClient.kt`: OkHttp WebSocket с `connectTimeout=5s`, `pingInterval=10s`,
  автопереподключение через 5 с (single-thread scheduler), generation-защита,
  ручной `disconnect()` отменяет реконнект, `shutdown()` для onDestroy.
- `SdrService.kt`: новые `onServerError` / `onReconnecting` / `onClosed`; очистка
  залипшего server error при нормальном `status` (`state != "error"`), статус
  «перепідключення…», новая action `ACTION_MULTI_OVERLAP` + `EXTRA_PERCENT`.
- `Models.kt`: `SpanChoice`, `SdrDeviceInfo`; в `Status` добавлены `multi`,
  `connectedDevices`, `multiOverlapPercent`, `spanChoices`, `devices`.
- `MainActivity.kt`: в `SpectrumTab` меню «Огляд» на `ExposedDropdownMenuBox`
  (по тем же правилам, что Linux/Windows), выбор rate → `ACTION_SAMPLE_RATE`, выбор
  overlap → `ACTION_MULTI_OVERLAP`; обновление ширины из state.
- Debug и release APK собраны; release подписан ключом из `.secrets/`
  (`KEYSTORE_FILE`, `KEYSTORE_PASSWORD`, `KEY_ALIAS=sdrscan`, `KEY_PASSWORD`; пароль
  лежит в `.secrets/keypass.txt` — не выводить в чат и не коммитить).
  Release: `client/android/app/build/outputs/apk/release/app-release.apk`.

### Android-сервер (`server/android-app/app/src/main/python/app/` и `java/com/sdrscan/server/`)
- Python-ядро синхронизировано с `server/core/app`: `config.py`, `scan.py`, `main.py`,
  `tuners/{__init__,base,rtltcp,multi,discovery,sdrplay}.py`.
  - В `main.py` сохранена Android-совместимая ветка импорта
    `WebSocketDisconnect as WebSocketDisconnected` для Starlette 0.27.
  - `models.py` намеренно оставлен Android-версией на pydantic v1 (`CompatModel`).
  - `server_launcher.py` принимает `rtl_endpoints`, выставляет
    `SDRSCAN_RTL_TCP_ENDPOINTS`, `SDRSCAN_RTL_TCP_ENDPOINTS_FILE` и патчит
    одноимённые поля `app.config` (Chaquopy переиспользует модуль между стартами).
  - `discovery.py` (Android-версия, **не перезаписывать десктопной из
    `server/core/app/tuners/discovery.py`**): `parse_android_endpoints`,
    `AndroidEndpoint`, `_make_android_endpoint_device`,
    `_build_android_endpoints`, `AndroidEndpointWatcher` — читает
    `filesDir/rtl_endpoints.txt` (строки вида `fobos 127.0.0.1:1234`,
    `sdrplay ...`, `hackrf ...`, `rtl ...`) каждую секунду и добавляет/удаляет
    слоты `MultiDevice` с нужным типом устройства (например, `fobos` →
    `FobosDevice`, а не `RtltcpDevice`; без этого сервер падает с
    `Connect call failed ('127.0.0.1', 1234)`). `create_devices("rtltcp")` при
    непустом `RTL_TCP_ENDPOINTS` всегда создаёт `MultiDevice` (даже с одним
    endpoint) и watcher. `MultiDevice.remove_device(dev_id)` добавлен в общее ядро.
  - `models.py` (Android-версия): обязательно сохранять
    `from . import _pydantic_compat` до импорта `pydantic` (иначе на Chaquopy
    pydantic v1 падает на `model_validator` и сервер не стартует).
  - Также только в Android-зеркале: `_pydantic_compat.py`,
    `tuners/sdrplay_bridge.py`; `tuners/rtlsdr.py` (десктопный direct-rtlsdr)
    в APK не нужен.
- **Мульти-SDR на Android (RTL-SDR) реализован:**
  - `UsbSdr.kt` переписан на список `ActiveStream` / `UsbStreamInfo`: один
    `UsbDeviceConnection`, отдельный порт (`base`, `base+1`, …) и отдельный
    транспорт на каждый RTL-SDR. `endpointString()` отдаёт список
    `127.0.0.1:port` в `ServerBridge` → `server_launcher`.
  - Режим A (`rtl_tcp`): один дочерний `rtl_tcp` процесс на донгл (существующий
    `NativeUsb.rtlTcpStart`).
  - Режим B (JNI): для **одного** донгла — прежний in-process `NativeUsb.nativeStart`;
    для **2+** донглов автоматически используется процессный транспорт (как A),
    потому что `native_stream.c` — single-device singleton. Нативный C-код не менялся.
  - `BootReceiver`: attach/detach/unlock при активной USB-сессии запускают
    `UsbSdr.reconcile()` (остановить/поднять стріми под текущий состав донглов и
    перезаписать `rtl_endpoints.txt`); новый донгл без разрешения добавляется после
    тапа по нему в списке USB (`requestDevicePermission` сам вызывает reconcile).
  - UI Android-сервера переделано под 4 вкладки как в Windows-сервере: **Сервер**,
    **Сканування**, **Пристрої**, **Налаштування** (карточки, компактные кнопки без
    переносов, тёмная тема, опрос `/api/status|profile|health` для дашборда).
  - **Исправлен запуск с одним донглом (проверено живьём на OnePlus 8 Pro / Android 13):**
    - `MainActivity` больше не запускает сервер в демо-режиме при выбранном USB-режиме,
      если `UsbSdr.startStream` не удался: показывает причину и ждёт повторной попытки.
      `BootReceiver` при неудачном USB-старте тоже не поднимает mock, а ждёт донгл/дозвіл.
    - Старт USB/Python вынесен с main-потока на `Dispatchers.IO`; добавлены
      `UsbSdr.progress` и `ServerState.starting/lastError` для статуса «Запуск…».
    - Ожидание разрешения USB: таймаут 20 с вместо 30, немедленный abort при
      `USB_DEVICE_DETACHED`; после выдачи разрешения из списка устройств вызывается
      `reconcile`.
    - На холодном старте (Chaquopy уже в процессе после установки) от нажатия
      «Запустити» до `GET /api/health` — **1.43 с**; один RTL2838 в режиме B
      (`JNI`) на `127.0.0.1:1234`, `backend=multi`, `sample_rate=2400000`,
      `connected=true`; демо-режим не включается.
    - Отдельно отмечено: отключение донгла через ~10 с после подключения (в логе
      20:22:41 attach → 20:22:53 detach) похоже на нехватку питания OTG/пассивный хаб;
      нужен USB-хаб с внешним питанием 5 В / 2–2.5 А.
  - **SDRplay RSP на Android (arm64) — додано місток через офіційний Linux ARM64 API 3.15:**
    - `android-usb/sdrplay/`: `bridge.c` (glibc-хелпер: сам піднімає `sdrplay_apiService`,
      використовує справжній `libsdrplay_api`, віддає Python 16-бітний planar IQ через
      локальний TCP: hello 92 байти + кадри `SPQ1` + 8-байтові команди), `shim.c`
      (`shm_open`/`shm_unlink` → `SDRPLAY_SHM_DIR`, бо на Android немає `/dev/shm`).
    - `tools/build_sdrplay_android.py`: збирає `libsdrshim.so`, patched libusb
      (`TERMUX_USB_FD`, SONAME `libusb-1.0.so.0`) та хелпер; пакує офіційні файли API і
      glibc 2.35 (Ubuntu 22.04 arm64) у `jniLibs/arm64-v8a/lib*glibc*.so`; застосовує
      бінарні патчі до glibc/ld.so (див. `android-usb/sdrplay/vendor/glibc_arm64/README.md`):
      `set_robust_list` → nop, `faccessat2` → `faccessat`; `rseq` вимкнено через
      `GLIBC_TUNABLES=glibc.pthread.rseq=0` (Android app seccomp вбиває їх SIGSYS).
    - `SdrplayBridge.kt`: створює symlink-теку `filesDir/sdrplay_runtime` з точними
      SONAME на файли з `nativeLibraryDir`, запускає loader → хелпер; `jni_bridge.c`
      `sdrplayStart()` передає USB fd як 198 (`TERMUX_USB_FD=198`) і env.
    - `UsbSdr.kt`: розпізнає SDRplay (VID `0x1df7`), додає `sdrplay ...` у
      `rtl_endpoints.txt`; `SdrplayBridgeDevice` у Python (підклас `RtltcpDevice`, драйвер
      `sdrplay`, 2.0–3.2 MS/s, 0–50 дБ) приймає 16-бітний IQ; `AndroidEndpointWatcher`
      працює з типізованими endpoint'ами (`rtl ...` / `sdrplay ...`) і додає/прибирає
      RSP у панорамі. `device_filter.xml` + автодозвіл USB поширено на VID `0x1df7`.
    - На x86_64-емуляторі SDRplay недоступний (немає arm64-бібліотек). Офіційні файли
      SDRplay поширюються за EULA (`vendor/sdrplay_linux_api_arm64/LICENSE-sdrplay.txt`).
    - **Перевірено живцем на OnePlus 8 Pro / Android 13 з реальним SDRplay RSP1**
      (`1df7:2500`, серійник `0000000001`): API service завантажує прошивку, RSP1
      перераховується (`/dev/bus/usb/001/003` → `004`/`005`) і з новим fd сервер
      працює: `/api/health` показує `SDRplay RSP 0000000001`, `sample_rate=2400000`,
      `psd_age_ms` 3–50 мс, клієнт отримує потік. Автоповтор при перерахуванні:
      `UsbSdr.startSdrplayStream()` ловить зникнення deviceId, зупиняє старий helper,
      чекає новий RSP (дозвіл USB Android зберігає), відкриває новий fd і повторює
      запуск. Для RSP1 перший helper може впасти на `sdrplay_api_Init` через reset —
      це теж ловиться і повторюється.
    - Особливості libusb для glibc-збірки (`tools/build_sdrplay_android.py`):
      `-D__ANDROID__=1` + stub `android/log.h`, щоб `linux_usbfs` не намагався створити
      netlink-сокет (SELinux `EACCES`) і вважав `/dev/bus/usb` наявним; `accept4()`
      замість `accept()` (glibc `accept` = syscall 202, який app seccomp вбиває SIGSYS);
      `find_usbfs_path` fallback для glibc-збірки.
    - Debug-only `com.sdrscan.server.action.SDRPLAY_PROBE` / `SdrplayBridge.probe()`
      лишається для перевірки рантайму без RSP (release-збірка ігнорує).
- Release APK собран и подписан тем же ключом и установлен на тестовый телефон
  (`192.168.50.202:37549`): `server/android-app/app/build/outputs/apk/release/app-release.apk`.
  Версия осталась `0.2.5a` (versionCode 20501); если нужен новый публичный релиз —
  поднять до `0.2.5b` и перевыпустить тег/ассеты.

### Документация
- Обновлены `docs/releases/v0.2.5.md`, `docs/wiki/Clients.md`,
  `docs/wiki/Spectrum-and-IQ.md`, `docs/wiki/Server.md`, `docs/wiki/Quick-Start.md`,
  `docs/help/src/client-linux.html`, `docs/help/src/client-android.html`,
  `docs/help/src/server-android.html`, `README.md` (описание всех клиентов, меню,
  мульти-RTL на Android-сервере и **SDRplay RSP на Android (arm64) через glibc-місток**;
  также исправлены устаревшие абзацы про «две вкладки» и «авто-демо при блокировке»).
- После правок SDRplay нужно пересобрать `python tools/build_docs.py` и
  `python tools/make_distrib.py --skip-docs` (как обычно).

## Проверки, которые уже прошли
- `py_compile` Linux-клиента и Android-сервера — OK.
- `test_linux_backend.py` (временный, вне репозитория): авто-реконнект после закрытия
  сервером, повторный hello, ручной disconnect без возобновления — OK.
- `span_menu.build_span_options`: 2 приёмника (4 варианта, выбран 25 %), 1 приёмник
  (240 кГц…2.4 МГц), 3 приёмника (один пункт), SDRplay (2.0/2.4/3.2 МГц), ожидание — OK.
- Android: `client\android\gradlew.bat assembleDebug` — BUILD SUCCESSFUL;
  `assembleRelease` (client и server, подписанные) — BUILD SUCCESSFUL.
- Android-сервер (мульти-RTL): временный `test_android_endpoints.py` проверяет
  `AndroidEndpointWatcher` + `MultiDevice.remove_device`/`add_device` на 2→1→3→0→1
  приёмниках (ширина 3.78→2.4→6.48→ожидание→2.4 МГц); `test_android_create_devices.py`
  проверяет ветку `create_devices("rtltcp")` с `RTL_TCP_ENDPOINTS`/файлом. Оба — OK.
- Android-сервер на OnePlus 8 Pro (Android 13, `192.168.50.202:37549`): холодный старт
  с одним RTL2838 (режим B/JNI) — `/api/health` через 1.43 с, демо не включается;
  фиксированный `0.2.5a` APK установлен.
- SDRplay Android bridge (RSP1 `1df7:2500`, Android 13):
  - `SdrplayBridgeDevice` + `MultiDevice` + `AndroidEndpointWatcher` проверены на
    временном fake-helper (TCP hello, `SPQ1` кадры, команды, typed endpoints) — OK.
  - На телефоне debug-сборка (re-sign release key): symlink-рантайм, loader → helper →
    `sdrplay_apiService`, `sdrplay_api_Open`, `ApiVersion 3.15`, `GetDevices=0` без RSP;
    лог `files/sdrplay_probe.log`. Debug-only broadcast
    `com.sdrscan.server.action.SDRPLAY_PROBE` (игнорируется release-сборкой) запускает
    `SdrplayBridge.probe`; используйте его для проверки рантайма без железа.
  - Первый запуск под app seccomp падал SIGSYS на `set_robust_list`/`faccessat2`; патчи
    glibc 2.35 + `GLIBC_TUNABLES` решили (подробности в `vendor/glibc_arm64/README.md`).
  - Поздний SIGSYS на `accept` (syscall 202) исправлен переходом на `accept4()`
    (bionic-совместимый syscall 242).
  - libusb для glibc сначала не видел usbfs (SELinux `EACCES` на `/dev/bus/usb`) и
    падал на netlink hotplug; исправлено сборкой с `-D__ANDROID__=1` + stub
    `android/log.h` и безусловным `/dev/bus/usb` в `find_usbfs_path`.
  - **Живой SDRplay RSP1 (`1df7:2500`) проверен**: первый helper загружает прошивку,
    RSP перераховується; `UsbSdr` автоматично ловить це, перезапускає helper на новому
    fd и поднимает сервер; `/api/health` та `/api/status` показывают живой SDRplay-поток
    (`psd_age_ms` 3–50 мс, `clients=1`). Полный цикл отключения/повторного подключения
    RSP ещё стоит проверить вручную (см. ниже).
- Linux-клиент GUI и Linux-сервер на Linux живьём не запускались (эта машина Windows).

## Что сделать в следующей Linux-сессии
1. Прочитать `HANDOFF.md`, `LINUX_VERIFY.md`, проверить `git status` и `git log -5` в указанной папке.
   В Linux-сессии пользователь попросит проверить работу сервера и Linux-клиента —
   пройти чек-лист `LINUX_VERIFY.md` (сервер в изолированной temp-папке, mock и реальные
   RTL-SDR/SDRplay при наличии, затем GTK4-клиент: запуск, подключение, спектр/водопад,
   звук, меню «Огляд», авто-реконнект) и записать результаты сюда.
2. Если нужно пересобрать дистрибутив на Linux:
   ```bash
   python3 tools/build_docs.py   # нужен системный Python с PyMuPDF/Node/Edge/CHM-инструментами
   python3 tools/make_distrib.py --skip-docs
   ```
   Linux тарболы (`server/core/app` + `server/linux` и `client/linux/sdrscan_gtk`)
   упаковываются из исходников; Android APK берутся из `app/build/outputs/apk/release/`.
3. Проверить Linux-сервер в изолированной временной папке (не трогать рабочие данные):
   `SDRSCAN_CONFIG`, `SDRSCAN_DATA`, `SDRSCAN_STATE`, `SDRSCAN_HOME`, `SDRSCAN_PORT`
   на свободный порт. Проверить `/api/health`, `/api/status`, `/ws`, `multi_overlap`,
   `sample_rate`, переключение 1↔2 приёмника; при наличии железа — RTL-SDR и SDRplay.
4. Проверить Linux-клиент под GTK4/GStreamer (`./run.sh` или с `xvfb-run`):
   подключение, обрыв сервера → «перепідключення…» и авто-возврат, ручной
   «Відключитись», меню «Огляд» (1 приёмник / 2 / 3 / 0), выбор 0/10/25/50 %.
   Убедиться, что PyGObject `Gtk.StringList.new(labels)` и `Gtk.DropDown.set_model`
   работают в целевой версии GTK4.
5. Проверить Android-сервер на реальном устройстве/эмуляторе:
   - один RTL-SDR, режим B — прежний JNI-стрім;
   - два RTL-SDR через OTG-хаб, режим B → два `rtl_tcp` процесса на 1234/1235,
     в клиенте мульти-панорама 3.78 МГц (25 %);
   - attach/detach при работающем сервере — панорама 2.4↔3.78/6.48 МГц без
     перезапуска сервера; донгл без разрешения после тапа появляется в панораме;
   - проверить лог `rtl_endpoints.txt` и `USB журнал`;
   - **SDRplay RSP (arm64)**: подключить RSP к OTG, разрешить USB, «Запустити USB» →
     в журнале `SDRplay bridge: …`, `selected SDRplay RSP serial=…`, `listening on
     127.0.0.1:<port>`, в Python `connected to SDRplay bridge`; проверить звук/спектр,
     перестройку частоты, gain, 2.0/2.4/3.2 MS/s, совместную панораму с RTL-SDR,
     отсоединение/повторное подключение. На реальном RSP ещё не проверялось.
     Для повторной проверки рантайма без железа — debug-зборка + broadcast
     `com.sdrscan.server.action.SDRPLAY_PROBE` (см. HANDOFF выше).
6. Не перезаписывать установленные `C:\Program Files\...` без явной просьбы; для
   Windows-сборок использовать `server\windows\.venv\Scripts\python.exe` и
   `tools\build_windows.ps1`; для документации — системный Python (PyMuPDF).
7. Новые изменения коммитить локально в `main`; push/релиз — только по запросу.

## Важные детали реализации (чтобы не сломать)
- `auto` всегда создаёт `MultiDevice`, даже с одним приёмником (нужно для hot-add).
- Для одного подключённого приёмника `MultiDevice` показывает его полную ширину;
  для чётного числа 2+ перекрытие внутренних срезов задаёт `multi_overlap_percent`
  (0–50 %, по умолчанию 25 %; 2×2.4 МГц: 0 %→4.32, 10 %→4.10, 25 %→3.78, 50 %→3.24).
  Для нечётного числа (3, 5, …) центральный приёмник стоит в центре, перекрытие не
  меняет сумму — клиенты показывают один пункт.
- `state.multi` — это «>1 устройство в списке», а не «режим MultiDevice»; клиенты
  определяют меню по `state.devices` (числу `connected`) и `span_choices`, а не по
  одному `multi`.
- SDRplay: `_api_acquire`/`_api_release` считают ссылки и не закрывают API под активным
  RSP; `RtlProcessManager` перезапускает зависший `rtl_tcp`; неудачные ретраи уже
  отключённого слота не должны вызывать `_on_topology_change` (иначе рвётся звук).
- SDRplay на Android: `SdrplayBridgeDevice` — отдельный класс для bridge-endpoint'ов;
  `AndroidEndpointWatcher` работает только с typed-форматом (`rtl host:port` /
  `sdrplay host:port`), plain `host:port` считается RTL. `SdrplayBridgeDevice` наследует
  DSP от `RtltcpDevice`, но читает 16-битные planar-кадры; не путать с Windows/Linux
  `SdrplayDevice` (там ctypes API). При правке протокола менять синхронно
  `android-usb/sdrplay/protocol.h`, `bridge.c` и `sdrplay_bridge.py`.
- SDRplay Android glibc: `libc_glibc.so` и `libld_glibc.so` в `jniLibs` — **патченные**
  копии (строятся `tools/build_sdrplay_android.py` из `vendor/glibc_arm64/`), не
  запускать glibc-хелпер без `GLIBC_TUNABLES=glibc.pthread.rseq=0` и `LD_PRELOAD=libsdrshim.so`.
  Требуется sysroot Ubuntu 22.04 arm64 в `SDRPLAY_GLIBC_SYSROOT` (по умолчанию
  `C:\Users\Max\AppData\Local\Temp\opencode\sdrplay_glibc\root`; при отсутствии —
  распаковать Ubuntu base 22.04.5 arm64 + dev пакеты).
- SDRplay Android runtime: `filesDir/sdrplay_runtime` содержит symlink'и с точными
  SONAME на `nativeLibraryDir/lib*.so`; helper/loader/API service запускаются только
  оттуда (APK legacy packaging). `UsbSdr` передаёт USB fd как 198. После изменения
  `jni_bridge.c` пересобрать `tools\build_usb.ps1`, после `bridge.c`/`shim.c`/vendor —
  `tools\build_sdrplay_android.py`, затем Gradle.
- Windows SDRplay служба: установщик `installer/windows/server.iss` настраивает
  `sc failure SDRplayAPIService ...` и запускает службу; на этой машине служба была
  вручную запущена и работает.
- Секреты Android-подписи лежат в `.secrets/`; не печатать `keypass.txt` в ответах и не
  коммитить изменения `.secrets` (проверить `.gitignore`).

## Полезные пути
- Ядро сервера: `server/core/app/` (`tuners/multi.py`, `discovery.py`, `sdrplay.py`,
  `scan.py`, `main.py`, `config.py`).
- Windows GUI: `server/windows-gui/`; Windows-клиент: `client/windows/SdrScan.Wpf/`.
- Linux-клиент: `client/linux/sdrscan_gtk/` (`app.py`, новый `span_menu.py`).
- Android-клиент: `client/android/app/src/main/java/com/sdrscan/client/`.
- Android-сервер: `server/android-app/app/src/main/python/app/` и
  `server/android-app/app/src/main/java/com/sdrscan/server/`.
- SDRplay Android bridge: `android-usb/sdrplay/{bridge.c,shim.c,protocol.h,vendor/}`,
  `tools/build_sdrplay_android.py`, `server/android-app/app/src/main/java/com/sdrscan/server/SdrplayBridge.kt`,
  `server/android-app/app/src/main/python/app/tuners/sdrplay_bridge.py`.
- Дистрибутив: `Дистрибутив/`; сборка Windows: `dist/windows/`.
- Документация: `docs/wiki/`, `docs/help/src/`, `docs/releases/v0.2.5.md`.
