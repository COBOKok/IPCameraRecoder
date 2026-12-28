# AGENTS_MULTICAM.md — памятка по MultiCamRecorder

> Отдельная независимая программа **MultiCamRecorder / «Мультикамера»**.
> Ветка: `feature/multicam-ftp` (отправлена в `origin`).
> Текущая версия: **1.0.2** (`multicam_app/__init__.py`).
> Последний функциональный коммит перед добавлением этой памятки: `62a7435`.
>
> **Исходная программа `IPCameraRecorder` не изменялась.** Не трогать её файлы:
> `camera_app/`, `run.py`, `run.bat`, `camera_recorder.spec`, `README.md`, старые тесты
> `tests/test_core.py`, `tests/e2e_*.py`. Все изменения новой версии — в `multicam_app/`,
> новых корневых файлах `run_multicam.*`, `multicam_recorder.spec`, `build_multicam.bat`,
> `README_MULTICAM.md`, `docs/multicam_*.png`, `tests/test_multicam*.py`.
>
> В корневом `AGENTS.md` есть указатель на эту памятку; общие правила русского языка,
> Qt-потоков, аккуратности с камерой и git из него продолжают действовать.

## Что уже сделано (кратко)

1. Создан отдельный пакет `multicam_app/` с собственным именем, настройками
   `%APPDATA%\MultiCamRecorder\settings.json`, точкой входа `run_multicam.py` и сборкой
   `dist\MultiCamRecorder\MultiCamRecorder.exe` (не коммитится, игнорируется git).
2. Поддержано несколько камер: каждая карточка имеет собственные подключение, предпросмотр,
   папку, длительность отрывка, кодек/качество, режим (`continuous`/`motion`), чувствительность,
   паузу после движения, детектор и процесс ffmpeg. Настройки/журнал/FTP вынесены из главной
   страницы; главная — компактная сетка карточек.
3. Добавлена отдельная страница FTP: реальная фоновая загрузка через `ftplib` (FTP и явный
   FTPS), очередь по одному файлу, тест подключения, журнал, счётчики. На FTP уходят **только
   отрывки автоматической записи по движению** (`segment_saved(info, motion_session=True)`).
4. Сохранены возможности оригинала: `copy`/H.264/H.265, `-f segment`, 1–10 минут, имена
   `camera_<ip>_<дата>_<время>_001.mp4`, авто-переподключение записи, защита диска 150 МБ,
   поиск RTSP-потока, полноэкранный просмотр, запись по движению с паузой.
5. Исправления после первых проверок:
   - при первой неудаче запуска записи, когда ffmpeg ещё не получил ни одного кадра, контроллер
     этой камеры приостанавливает её предпросмотр (освобождает клиентский слот камеры), ждёт
     3 с и повторяет запись; после остановки записи предпросмотр возвращается автоматически;
   - автоосвобождение работает независимо от того, в каком состоянии был предпросмотр
     (`live`/`reconnecting`/`connecting`), главное — что объект `PreviewWorker` ещё есть;
   - если запись не получает кадры, пауза после движения не отсчитывается до первого прогресса;
   - ошибки выходного файла (права/место/путь) распознаются отдельно: предпросмотр **не**
     трогаем, сессию останавливаем без бесконечного цикла и показываем настоящую ошибку;
   - журнал больше не маскирует реальную ошибку последней строкой ffmpeg
     `Nothing was written into output file…`: `Recorder._last_error_detail()` выбирает первые
     информативные строки (`Failed to open segment…`, `Could not write header…`, RTSP-ошибки и т. п.);
   - **в версии 1.0.2 удалена пробная запись `.multicam_write_test_*.tmp`**. Её нельзя
     возвращать: на ограниченном запуске в среде агента именно она давала `Permission denied`
     до запуска ffmpeg, тогда как оригинал просто запускал ffmpeg. Права проверяет ffmpeg.

## Важно про запуск и права (не перепутать с ошибкой кода)

В среде DeepSeek Harness с файловой песочницей `workspace-write` (в том числе при запуске
exe через CUA или терминал агента) процесс ограничен записью только в рабочую папку:

- `%APPDATA%\MultiCamRecorder` может не создаться (каталог настроек отсутствует, настройки
  не сохраняются — `app_data_dir()` намеренно глотает `OSError`, приложение не падает);
- запись в `F:\Video`, `C:\Users\...\Videos` и т. п. даёт `Errno 13 / Permission denied`
  и у Python, и у ffmpeg;
- это ограничение **среды запуска**, а не прав программы. На другом компьютере / при обычном
  запуске двойным щелчком по exe из Проводника те же файлы пишутся.

При проверке на этой машине запускайте exe **из Проводника Windows напрямую**, а не через
карточку файла в чате/агентский терминал. Для тестов в песочнице используйте папки внутри
`E:\OpenCode\Camera` (например `_test_*`), иначе получите ложный `Permission denied`.
Не добавляйте в код обход песочницы и не делайте пробные файлы в папке видео.

`tempfile.mkdtemp()` в этой песочнице создаёт каталоги с необычными правами (их потом может
не удалить даже `Remove-Item`); в тестах используется `WorkspaceTemp` из новых тестовых файлов:
`Path('_test_multicam_...').mkdir()` в корне проекта и `shutil.rmtree(..., ignore_errors=True)`.
После проверок удалять все `_*` в корне и не оставлять `ffmpeg`/`MultiCamRecorder`/`python`.

## Архитектура `multicam_app/`

- `__init__.py` — `__version__ = "1.0.2"`, `APP_NAME = "MultiCamRecorder"`.
- `app.py` / `__main__.py` — `create_app`, `--version`, `--smoke-test`; `run_multicam.py` — запуск.
- `config.py` — `CameraConfig`, `FtpConfig`, `AppConfig`; `%APPDATA%\MultiCamRecorder\settings.json`,
  `version: 2`; список `cameras` и объект `ftp`. Валидация/нормализация (`normalize_camera`,
  `normalize_ftp`), миграция старого одиночного JSON (`host`, `folder`, … в корне → одна камера),
  пустой список камер сохраняется, дубли id исправляются при загрузке, папки камеры по умолчанию
  `Videos\MultiCam\<безопасное имя>`, `normalize_remote_dir` (всегда `/...`, без `..`).
  Пароли камер и FTP остаются в памяти на сессию, но в JSON пишутся пустыми при снятой
  «Запомнить пароль» (`save_config` чистит копию, живой `cfg` не обнуляет).
- `camera_controller.py` — `CameraController(QObject)`: одна камера = свой `PreviewWorker`,
  `Recorder`, `MotionDetector`, `QTimer` (200 мс). Сигналы: `frame_ready(QImage)`,
  `state_changed()`, `log(str)`, `config_changed()`, `segment_saved(dict, bool)`. Карточка
  читает свойства контроллера (`preview_state`, `rec_ui_state`, `badge_*`, `rec_status_*`,
  `motion_*`, `progress_value`, `*_button_*` и т. д.) при `state_changed`. Методы:
  `toggle_connection/connect_camera/disconnect_camera`, `toggle_record`, `update_config`
  (нельзя менять параметры подключения при открытом предпросмотре; запись блокирует настройки),
  `set_record_mode`, `open_folder`, `prepare_shutdown`, `shutdown`.
  Состояния предпросмотра: `idle | connecting | live | reconnecting | paused`.
  Состояния записи: `idle | starting | recording | reconnecting | stopping`.
  Важные поля: `_recording_logged` (был ли положительный прогресс ffmpeg),
  `_preview_paused_for_recording`, `_pause_fallback_logged`, `_shutting_down`.
- `camera_card.py` — компактная карточка: название, бейдж, `VideoWidget`, строка информации,
  кнопки «Подключиться/Отключиться», комбобокс режима, запись, ⚙, прогресс, время, «Папка»,
  статус записи и движения. Видео фиксированной высоты (169–380 px по ширине) в `resizeEvent`.
  Двойной щелчок — полноэкранный просмотр этой камеры.
- `camera_dialog.py` — `CameraSettingsDialog`: вкладки «Подключение» и «Запись и движение»;
  поиск потока `DetectWorker`; поля подключения заблокированы при открытом предпросмотре,
  параметры записи — только во время записи; удаление камеры возвращает `delete_camera=True`;
  `done()`/`closeEvent()` останавливают поиск.
- `main_window.py` — `MainWindow`: шапка (сводка, FTP, Журнал, ＋ Камера), сетка 2 колонки
  (одна камера занимает всю ширину), добавление/редактирование/удаление, общий журнал (до 5000
  строк в памяти), FTP-менеджер, полноэкранное окно. При закрытии: подтверждение при активной
  записи, `prepare_shutdown()` всем контроллерам, `stop_and_wait(8000)` пишущим, сохранение
  настроек, остановка предпросмотров/ffmpeg/FTP. `_closing=True` запрещает ставить новые FTP-
  загрузки при закрытии. FTP: `_on_segment_saved(cid, info, motion_session)` ставит в очередь
  только при `motion_session=True` и включённом FTP; имя `make_remote_name(имя камеры, путь)`.
- `aux_windows.py` — `LogDialog` (общий журнал) и `CameraFullscreenWindow` (Esc/двойной щелчок/F11,
  автоматически следует за состоянием контроллера; закрытие через `closed`).
- `ftp_client.py` — чистый FTP-клиент: `connect_ftp` (FTP / явный `FTP_TLS`: `connect` → `auth` →
  `login` → `prot_p` → `set_pasv`), `ensure_remote_dir` (сначала абсолютный путь; если сервер не
  принимает абсолютные — создаёт относительно текущего каталога), `upload_file` (STOR через
  `storbinary`), `test_connection`, `friendly_ftp_error`, `make_remote_name`. `ftp_factory`
  в `upload_file` — только для тестов.
- `ftp_queue.py` — `FtpUploadManager`: очередь `deque`, один `FtpUploadWorker` (QThread) за раз;
  результаты читаются после `finished`; счётчики `uploaded_count`, `failed_count`, `pending_count`,
  `last_error` не очищается при следующем успехе; `upload_finished(path, ok)`, `log`, `status_changed`.
  `FtpTestWorker` — фоновая проверка подключения. Очередь не сохраняется между запусками,
  без повторов/докачки; при выходе `shutdown()` обрывает активную загрузку. Для тестов у
  менеджера есть `upload_func`.
- `ftp_dialog.py` — `FtpSettingsDialog`: включение, хост, порт, логин/пароль/«запомнить», TLS,
  пассивный режим, удалённая папка, таймаут 5–120 с, «Проверить подключение», статус очереди.
  `result_config()`, `enabled` без хоста не сохраняется.
- `recorder.py` — копия рабочего `camera_app/recorder.py` с добавлениями:
  `last_problem`, `last_problem_is_output`, `set_reconnect_delay(ms)`; `_last_error_detail()`
  выбирает до 3 первых информативных строк stderr (приоритет словам failed/error/could not/…,
  маскирует URL через `mask_url`), а не последнюю строку;
  `_OUTPUT_ERROR_MARKERS` — только признаки ошибки выходного файла (`failed to open segment`,
  `could not write header`, `error opening output`, `failed to open output`, …);
  `_last_problem_is_output` определяется по stderr в `_on_finished`. **Аргументы ffmpeg не
  менять**: `copy` без перекодирования, H.264/H.265 — `yuv420p`, отключение сценовых
  переключений, `-force_key_frames`, `-tag:v hvc1` H.265, `-segment_time_delta 1.0`, звук AAC 32k.
  `start()` только делает `mkdir`, удаляет старые `<prefix>_NNN.mp4` и запускает QProcess —
  никаких пробных `.tmp`-файлов.
- `preview.py`, `motion.py`, `detector.py`, `rtsp.py`, `util.py` — копии оригинальных модулей
  без изменения поведения; `widgets.py`, `theme.py` — с уменьшенным минимальным размером видео
  и новыми QSS-стилями карточек/диалогов/вкладок.
- `smoke.py` — адаптированный smoke: первая камера, подключение, `copy` и H.264 по 3 с,
  JSON-отчёт. Для песочницы поддерживает `MULTICAM_SMOKE_DIR` (каталог для временных файлов,
  иначе системный `%TEMP%`). В песочнице `QProcess` может не создать pipe — это ограничение
  среды, а не логики; на обычном Windows и в CUA-exe проверено.

## Логика записи/движения/ошибок — что не сломать

1. **Один ffmpeg на камеру**. `Recorder.start(url, prefix, duration)`; сессия пишет отрывки
   `-f segment`, при обрыве сама перезапускается (через 1.5 с; после fallback — 3 с), не
   заканчивая сессию. Имя серии не меняется при перезапусках; номер следующего отрывка растёт.
2. **Движение**: детектор работает при живом предпросмотре, сбрасывается при открытии/
   переподключении. Автозапуск/продление только в `record_mode == "motion"`. После ручного
   стопа пауза перед автозапуском `max(hold, 5)` с; после ошибки — 5 с. Настройки камеры
   блокируются только у записывающей камеры. Если `_recording_logged` ещё False, таймер паузы
   не должен останавливать сессию (в т. ч. во время fallback).
3. **Fallback по подключению**: в `_on_rec_state("reconnecting")`, если запись ещё не получала
   кадров, есть активный `_preview` (в любом состоянии) и fallback ещё не делался:
   - залогировать `recorder.last_problem`;
   - `_pause_preview_for_recording()` — `stop()`, `wait(1500)`; при таймауте worker в `_zombies`;
     состояние `paused`, информационный плейсхолдер, `_reset_motion_state()`;
   - `recorder.set_reconnect_delay(3000)`;
   - статус/бейдж «подготовка», по завершении записи `_resume_preview_after_recording()`.
   Второй сбой без предпросмотра логируется один раз с подсказкой закрыть другие просмотры/
   выбрать дополнительный поток. **Не** трогать другие камеры. На проверенной камере
   `192.168.1.196` одновременно проходят 3 клиента основного потока; четвёртый OpenCV
   зависает/не получает кадры. Реальный тест fallback: 3 предпросмотра + запись → через ~20 с
   первый сбой, предпросмотр камеры 1 остановлен, через 3 с запись пошла, сохранились отрывки.
4. **Ошибка выходного файла**: если `not _recording_logged` и `recorder.last_problem_is_output`,
   не приостанавливать предпросмотр; залогировать «Запись не может открыть файл в папке …»,
   статус `Ошибка записи файла…`, бейдж error, через `QTimer.singleShot(0, _stop_recording(auto=True))`
   остановить сессию (не вызывать `stop()` реентерабельно внутри `_on_rec_state`). После
   `_on_rec_finished` покажется настоящая ошибка. Не возвращать пробный `.tmp`-файл в папку!
5. `Recorder._last_error_detail()` не должен заканчиваться строкой `Nothing was written…`, если
   в stderr есть более ранняя причина. `friendly_rtsp_error` применяется к выбранным строкам.
6. Смена `cfg` во время записи запрещена (`update_config` возвращает False); во время
   предпросмотра нельзя менять параметры подключения, но можно настройки записи.
7. При закрытии программы: `MainWindow.closeEvent` → подтверждение → `prepare_shutdown()`
   контроллерам → `stop_and_wait` пишущим → сохранение настроек → закрыть окна/контроллеры →
   FTP shutdown. Не оставлять ffmpeg после закрытия.

## Команды

Из корня `E:\OpenCode\Camera` (PowerShell, для кириллицы:
`$env:PYTHONIOENCODING='utf-8'; [Console]::OutputEncoding=[Text.Encoding]::UTF8`):

```powershell
# Запуск новой программы
python run_multicam.py
python -m multicam_app
python -m multicam_app --version          # MultiCamRecorder 1.0.2
python -m multicam_app --smoke-test report.json

# В песочнице (папка для временных файлов внутри workspace)
$env:MULTICAM_SMOKE_DIR='.'
python -m multicam_app --smoke-test _smoke.json

# Тесты новой программы (34 теста, без камеры; offscreen задаётся внутри тестов)
python -m compileall -q multicam_app
python -m unittest tests.test_multicam tests.test_multicam_ui

# Все тесты репозитория (старые + новые; в обычном Windows, не в песочнице)
python -m unittest discover -s tests -p "test_*.py"

# Сборка и проверка exe
python -m PyInstaller --noconfirm --clean multicam_recorder.spec
dist\MultiCamRecorder\MultiCamRecorder.exe --smoke-test report.json
# или build_multicam.bat (проверяет ffmpeg и строит тот же dist\MultiCamRecorder)
```

Старые e2e-команды оригинала (`tests\e2e_features.py`, `e2e_codec_motion.py`, `e2e_gui.py`)
относятся к `IPCameraRecorder`, не запускаются для новой программы; для новой есть свои
`tests/test_multicam.py` и `tests/test_multicam_ui.py`.

## Тесты и что ими покрыто

- `tests/test_multicam.py`: конфиг и миграция legacy, пароли, несколько камер, валидация,
  `app_data_dir` при недоступном APPDATA, FTP-клиент (FTP/FTPS, relative/absolute каталоги,
  STOR, ошибки), очередь FTP (последовательность, ошибка одного файла, статусы, отмена),
  диагностика Recorder (не маскировать `Nothing was written…`; RTSP-ошибка остаётся узнаваемой).
- `tests/test_multicam_ui.py`: контроллеры независимы (режим/настройки/блокировки), fallback
  при `live` и `reconnecting`, fallback не срабатывает после прогресса, ошибка выходного файла
  не трогает предпросмотр, пауза движения не тикает до старта записи; окно: карточки, сводка,
  сохранение режимов по камерам, блокировка только пишущей камеры, пустой список камер,
  диалог камеры, FTP-диалог, отправка на FTP только motion-сегментов.
- Все тесты используют `WorkspaceTemp` в корне проекта (`_test_multicam_*`), а не `tempfile`.
- Проверено вручную на реальной камере: предпросмотр, запись `copy` (35 с, ~3.9 МБ) и H.264
  в собранном exe; одновременный предпросмотр двух потоков (main+sub) и независимое
  отключение; реальный fallback на трёх предпросмотрах; запуск exe 1.0.2 проверялся через CUA
  (в песочнице — только чтение/запись workspace). При проверках в CUA не забывать: файлы вне
  workspace недоступны на запись.

## Документация и скриншоты

- `README_MULTICAM.md` — пользовательская документация (запуск, карточки, настройки камеры,
  FTP, ограничения, тесты, отличия от оригинала). При изменении поведения обновлять её.
- `docs/multicam_main.png`, `docs/multicam_camera_settings.png`, `docs/multicam_ftp_settings.png`
  — скриншоты новой программы (сняты через Qt `grab()` с `WA_DontShowOnScreen` и реальными
  шрифтами Windows; в offscreen-режиме шрифты могут отрисоваться квадратиками — это не баг UI).
- Версия в `multicam_app/__init__.py` и строка запуска в журнале
  `MultiCamRecorder <version> запущен…` должны совпадать с README.

## Git и ограничения

- Ветка `feature/multicam-ftp`, коммиты: `7eed40e` (1.0.0), `3c2a0dc`, `ff67489`,
  `588c6c7` (1.0.1), `62a7435` (1.0.2); документация этой памятки — следующим коммитом.
  `git push origin feature/multicam-ftp`; в обычном режиме DSH помощник учётных данных Git
  блокируется, для push может понадобиться разовое разрешение полного доступа.
- Не коммитить `dist/`, `build/`, `ffmpeg/*.exe`, `*.zip`, `report.json`, `*.log`, временные
  `_*` в корне; `.gitignore` уже содержит `/_*`. Не менять исходные файлы `IPCameraRecorder`;
  проверка: `git diff main -- camera_app run.py run.bat camera_recorder.spec README.md` пуст.
- `AGENTS.md` (корневая памятка с указателем на эту) и `AGENTS_MULTICAM.md` должны быть в
  ветке, чтобы новая сессия сразу видела контекст. `AGENTS.md` до этой задачи был
  неотслеживаемым — при коммите он добавляется в ветку вместе с указателем, исходный текст
  инструкций оригинала при этом сохраняется.
- Не «улучшать» попутно оригинальный `camera_app/` и не смешивать настройки двух программ:
  новые файлы — только `%APPDATA%\MultiCamRecorder\settings.json`.
