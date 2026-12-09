# Точка возобновления — 09.12.2026

**Конечный продукт не принят.** Исходная история 0.3 сохранена, main без откатов. Владелец явно разрешил публичный репозиторий `dmnz734p-hue/Perek_Ai`; права не менялись. Секреты, реальные базы и модели в Git не включены. Внешних действий на площадках нет.

## Текущий Windows этап

CI https://github.com/dmnz734p-hue/Perek_Ai/actions/runs/48218859225 (180ff10) **полностью PASS** на Windows Server 2022 x64/Python 3.12.8/PyInstaller 6.11.1/Inno 6.3.3:

- 166 unit tests PASS, включая mutex, crash/restart и резервирование.
- Настоящий frozen self-check PASS, SQLite 3.45.3/Tcl 8.6.15.
- Настоящий frozen GUI на 1024×768: окно 960×640,39 контролов/виджетов проверены; цена продавца 740000/потолок 760000 вкарточке, директор, сохранённый черновик очереди, штатное закрытие/дренирование потоков, clean marker и повторное чтение БД.
- Изолированный install0.3.0→upgrade0.3.1→uninstall→reinstall→uninstall PASS; installed frozen self-check, GUI после install/reinstall; guards папкиБД/junction/работающего mutex PASS; SHA256 syntheticDB/profile/fake-secret sentinel неизменны.
- Доказательства: `docs/evidence/windows-48218859225/`. Это Server 2022, не приёмка Windows 10/11. Lifecycle использовал тестовый AppId, не exact delivery.

Оставшиеся два пробела этого этапа выявлены до выдачи файла: Inno DiskSpanning создал обязательный внешний.bin даже длямаленького payload; exact скачиваемый installer с production AppId не запускался. В**1c01349** включён один self-contained EXE (`DiskSpanning=no`), добавлен тест точных delivery bytes: отказ при существующем productionregistry/data, изолированная установка, сравнение основного EXE, actual GUI, удаление, SHA256 synthetic базы вреальном Windows known-folder до/после и неизменность installer hash. `.spec` PyInstaller исключён из Git как generated file. PowerShell7.4.6 parser PASS.

CI https://github.com/dmnz734p-hue/Perek_Ai/actions/runs/48219575002 **SUCCESS**. Exact delivery installation/self-check/GUI/uninstall и SHA256 стандартной synthetic базы PASS. Файл один, без .bin, 11 971 128 байт; SHA256 `8e405a6a14be5bc439e1fdac5288889d99c724b21eef1a91b5213d209a739493`. Исходник 1c01349, dirty=false. Все хеши скачанного artifact сверены. Файл для выдачи в исходном чате: `/workspace/PEREKUP-AI-PRO/release/PEREKUP-AI-PRO-Engineering-Setup.exe`, соседний `.sha256` и `ENGINEERING-VALIDATION.md`. Попытка загрузки в GitHub Releases вернула HTTP 401 на uploads.github.com; release/asset не опубликованы (API releases вернул пустой список). Разрешения не менялись. Для выдачи используется штатная ссылка на файл Cloud; в поддерживаемом клиенте Save as… скачивает копию. Доказательства: `docs/evidence/windows-48219575002/`; подробности: `WINDOWS-ENGINEERING-VALIDATION-2026-12-09.md`. Следующее действие — чистая целевая Windows 10/11 и оставшаяся продуктовая приёмка, не повтор уже пройденного CI. Инженерная сборка без моделей не переименована в конечный продукт.

## Сохранённая реализация и пределы приёмки

- OS single-instance lock/Windows mutex, маркер dirty/clean, проверка SQLite до миграций, пауза послеаварии; GUI ждёт worker/VK/AI и останавливает только свой model child до clean.
- Карточка сделки с происхождением цены, условиями, актуальностью и капиталом; директор `сделка ID`; owner-onlyVK протестирован тестовым транспортом. JSON import атомарный; VIN merge наследует ручной перехват; late AI результат сравнивается с текущей БД до сохранения.
- Измеритель 168 часов использует UUID/monotonic/gap/integrity; heartbeat30 с. **168 часов фактически не выполнены**, быстрые smoke не засчитываются.
- Реальный Linux CPU inference0.8B непригоден для переговоров; 4B прошла триузких сценария(14.997/11.346/9.341 с), но коммерческое качество не принято. 9B/vision/голос не испытаны. Runtime pins47Linux/75Windows файлов проверены поофициальным источникам. См.MODEL-VALIDATION.md. Винженерном Windows installer моделей нет; большой model bundle иполный лицензионный аудит не закрыты.
- Полная продуктовая приёмка также требует чистых Windows 10/11 x64, реальных разрешённых интеграций/VK, целевого оборудования/сетиРФ, полной модели/директора/voice/vision/экспертизы и 168 часов. Финальноеимя `PEREKUP-AI-PRO-Setup.exe` инженерной сборке не присваивается.

Воспроизведение: `.\scripts\build-windows.ps1`, затем `.\scripts\build-lifecycle-test.ps1` наотдельной Windows x64 (вне CI требуется `-DisposableTestMachine`). Нет фоновой 168-часовой проверки. Проверки иконкретные старые сбои: `docs/evidence/windows-48094708493/`, `windows-48096007123/`, `windows-48096878608/`, `windows-48097787616/`, `windows-48218396452/`. После успешных проверок безновогоизменения ихповторять не нужно.

## 09.12.2026 — локальный импорт CSV
Владелец подтвердил запуск ранее выданного EXE на своём ПК; на скриншоте рабочее окно ядра 0.3. Это не заменяет полную приёмку Windows 10/11.
В следующую сборку добавлена кнопка «Импорт CSV / JSON»: UTF‑8 (включая Excel BOM), предпросмотр перед записью, транзакционный откат, обновление известной карточки по паре источник + ID; пустые необязательные поля CSV не стирают имеющиеся значения. Сайты не опрашиваются, сообщения не отправляются. Шаблон: `docs/listing-import-example.csv`, строки демонстрационные; замените их своими данными.
Проверка Linux: `python -m unittest discover -s tests -q`: 169 прошли, один Windows‑only пропущен. Новый установщик ещё не проверен.
