# Продолжение ветки saved-search-inbox — 09.12.2026

Текущая ветка `feature/saved-search-inbox`, старт строго с запрошенного `fbfc8686d6753ea87a3c4424c7f78211a911ba19`; прежние изменения не откатывались. Коммиты продолжения: `ea5dde2` (почта, очередь, DPAPI, локальная установка модели, VK notifications, inbound Auto.ru), `6c830c5` (независимая Windows model validation). Владелец уже запустил прежнюю инженерную0.3; её повторная выдача не является целью. **Готовность конечного продукта не объявляется.**

## Реальные доступы

В подключённой Gmail два read-only поиска (включая `in:anywhere` по доменам drom.ru/auto.ru) не нашли официальных уведомлений. Реальные From/структура письма/цены/задержка не проверены. Переписка, секреты и реальные письма вGit не сохранялись. Нужны уведомления сохранённых поисков в доступной почте; локальные IMAP-реквизиты вводятся только в Windows-приложении, не в чате. Подписка email не даёт прав читать или отправлять чаты.

Официальные каналы исследованы и ограничения зафиксированы в `CHANNEL-VALIDATION.md`: Auto.ru chat API существует, но нужен выданный площадкой API token/session и разрешённые цели/методы; доступ личного закупщика/создание первого контакта не подтверждены. Для Drom разрешённый API автопереписки не найден. Не обходить CAPTCHA/внутренние endpoint. VK-сообщество/его реальный транспорт ещё не подключены.

## Сделано в этом продолжении

- Постоянная отдельная очередь кандидатов: канонические ссылки, дедуп UID/содержимого/provider+ID, карантин конфликтов, повторный разбор с сохранением старой ошибки. Без фиктивной цены, listings и отправок. Crash до commit и после Inbox commit до IMAP checkpoint проверены настоящими subprocess.
- Read-only IMAP выделенной папки: TLS/official host list/EXAMINE/BODY.PEEK, UIDVALIDITY/cursor, ограниченные пакеты, без Seen/удаления/редиректов. Source UI автоматически показывает кандидатов; не требует вручную вносить объявления.
- DPAPI CurrentUser: атомарные шифрованные настройки почты/VK/API, без plaintext fallback/изменения ACL; безопасные ошибки. Автовосстановление только ранее подключённых источников; закрытие ждёт фоновые службы и не запускает новые.
- Owner-only VK: постоянные уведомления о кандидатах/черновиках, дедуп и uncertain без автоповтора, черновик не sent продавцу. API Auto.ru только чтение существующих комнат, явное проверенное сопоставление карточки, atomic reply ingestion/cursor; отправки/создания комнат нет.
- Установка официального runtime+Qwen3.5 text4B из приложения: pinned SHA/licences, resume/cancel, RAM/disk preflight, защищённый staging и собственный loopback runtime. 4B не признана коммерчески пригодной; vision/voice не включены. Никаких обязательных подписок или ручной установки Python.

## Проверки и следующий шаг

Первый интеграционный Linux-прогон:247tests OK,2 Windows-only skip; журнал `evidence/2026-12-09-inbox/linux-first-integration-tests.txt`. Поздние изменения дополнительно проверены targeted tests; актуальное общее число определит финальный nativeCI. Предыдущие PASS повторно не засчитываются новым функциям.

Модель Windows: https://github.com/dmnz734p-hue/Perek_Ai/actions/runs/48406598568 (6c830c5), только native model job, сборка пропущена намеренно. Выполняется реальная загрузка, проверка всего pinned Windows runtime/весов и3 inference сценария. Результат SUCCESS: реальная загрузка4 392 182 893байт/установка106.25с, runtime7.781с, inference6.172/4.688/5.203с,75runtime pins+веса+лицензии PASS, childостановлен иownedtempудалён. Доказательство `evidence/windows-model-48406598568/windows-model-validation.json`. quality_accepted=false: условнаяцена вызвала неподтверждённую предпосылку одефектах; это техническийPASS, не коммерческаяприёмка и не frozen-app test. Отдельный новый workflow отсутствует вdefault main, поэтому dispatch выполнен через зарегистрированный windows-engineering с inputs validate_model=true/model_only=true; main/permissions не менялись.

Окно API Auto.ru интегрировано в `da5f4f9`. Native CI https://github.com/dmnz734p-hue/Perek_Ai/actions/runs/48407400896:262tests PASS безSKIP, включая реальный DPAPI; frozenGUI main960×640/Sources850×600/API850×600 PASS, диалоги не подключают сеть и не подставляют учётные данные. Lifecycle сообщилPASS, installerSHA совпал (`161894dc81610272f5c2ed69c9260d89b7b08266a84246946e6f4682ea52dae7`), **но artifactнепринят целиком**: SHA lifecycle/delivery-uninstall.log изменилсяпослерасчёта. Пиннутыйuninstaller launcher завершилсяраньше временногоchild; result21:20:18.623 предшествовалфиналуLogclosed21:20:19.040. Старыефакты/расхождение сохранены в `evidence/windows-48407400896/download-verification.json`.

В `fbe22ae` harness ждёт terminalsuccess+Logclosed и эксклюзивный доступ кlog перед сохранностьюданных/result/checksums. PowerShell7parserPASS. Запущен повтор толькосборки/инсталлятора: https://github.com/dmnz734p-hue/Perek_Ai/actions/runs/48408491248 . Модельнеповторялась. Следующее: скачать artifact, сверитьВСЕстрокиSHA256SUMS иточныйEXE/lifecycle; обновить статус. Инженерныйpayloadневыдаватьзафинал. Фактические живые письма/разрешённые интеграции, рыночная калибровка и полноценные переговоры, Windows10/11 и168часов остаются незавершёнными. Новый промежуточный EXE не выдавать за заказанный результат.

---

## История предыдущего инженерного этапа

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
