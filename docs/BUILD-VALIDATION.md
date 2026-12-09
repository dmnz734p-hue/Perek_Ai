> Актуальный результат09.12: run48219575002 SUCCESS, один self-contained инженерный EXE,166tests/GUI/exactinstaller lifecycle PASS наWindows Server2022. Полный протокол: WINDOWS-ENGINEERING-VALIDATION-2026-12-09.md. Windows10/11 ипродуктовая приёмка не засчитаны. Следующие блоки сохраняют исторический аудит.

> Обновление 09.12.2026: ниже сохранён исторический аудит 08.12. Нативный Windows CI уже запущен;166 тестов и frozen self-check прошли. Первый строгий GUI на 1024×768 выявил ошибки компоновки/готовности окна; исправления сохранены в 7748580,6bb9a08,06259c6,01b26e3. Текущий прогон: https://github.com/dmnz734p-hue/Perek_Ai/actions/runs/48218396452 . Установка/обновление/удаление ещё ожидают успешного GUI. Проверка Inno теперь выполняется output-disabled компиляцией и строкой версии engine 6.3.3, а не FileVersion launcher 0.0.0.0. Актуальная точка продолжения: STATUS.md.

# Windows-сборка: аудит 08.12.2026

Статус: инженерная цепочка подготовлена; Windows-сборка, установка и финальный выпуск **не проверены**. Файл `PEREKUP-AI-PRO-Setup.exe` не создан. Текущая среда Linux x86_64, CPython 3.12.14; Windows/Wine отсутствуют; позднее добавлен изолированный portable PowerShell только для синтаксических проверок (см. ниже). Исходный архив не содержал установщика, моделей или runtime Ollama. Настоящее оборудование, права площадок, VK, сеть РФ и 168 часов не подтверждены.

## Что изменено

- `scripts/requirements-build.lock`: точные версии семи build-зависимостей PyInstaller с SHA256 конкретных Windows x64/universal wheels из официального PyPI. Это сохранение выбранного PyInstaller 6.11.1 с фиксированными транзитивными зависимостями, не утверждение, что старая версия оптимальна или прошла текущий security-аудит.
- `scripts/build-windows.ps1` отказывается работать на иной ОС, требует CPython 3.12 x64/PyInstaller 6.11.1, запускает тесты перед упаковкой, удаляет только generated `build/dist/release`, проверяет frozen EXE через отдельный процесс с тайм-аутом 60 с. Старые артефакты не переживают новую попытку сборки.
- `run.py --self-check НОВЫЙ_ОТЧЁТ.json`: изолированная временная SQLite, черновик, расчёт, повторное открытие, резервная копия и Tcl. Рабочая БД и сеть не используются, существующий файл отчёта не перезаписывается. Проверка не доказывает GUI, установки или интеграций.
- `scripts/build_manifest.py`: версии build-зависимостей сверяются с lock; фиксируются ревизия Git, наличие незакоммиченных изменений, платформа, хеш компилятора, исходников и frozen-файлов. В комплект добавляются найденные тексты лицензий и Python LICENSE; manifest явно содержит `product_accepted: false` и блокеры. Это инвентаризация, не автоматическое заключение о соблюдении всех лицензий.
- CI закреплён на Windows Server 2022, CPython 3.12.8 и Inno Setup 6.3.3; зависимости устанавливаются с `--require-hashes --only-binary=:all:`. Тесты, frozen-smoke, manifest, notices и SHA256SUMS сохраняются в инженерном artifact. Наличие artifact не означает продуктовую приёмку.
- Название установщика остаётся `PEREKUP-AI-PRO-Engineering-Setup.exe`. У него нет статуса финального продукта. Данные в `%LOCALAPPDATA%/PerekupAI` не перечислены как удаляемые Inno Setup; удаление/обновление всё равно требуют реального испытания.

## Воспроизведение

На выделенной Windows x64 build-машине с CPython 3.12 x64, Inno Setup 6.3.3 и Git:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install --only-binary=:all: --require-hashes -r scripts/requirements-build.lock
.\scripts\build-windows.ps1 -Python .venv\Scripts\python.exe
```

Сценарий не устанавливает ничего на целевой компьютер пользователя. Это команды разработчика. В итоговой поставке ручные зависимости недопустимы. Сам CI в этой сессии не запускался. Не заявляется побитовая воспроизводимость: Windows/Python patch, compiler binary и Actions runner фиксируются в доказательствах, однако системные DLL, toolchain и источники Inno требуют дальнейшего полного закрепления.

В текущей Linux-среде выполнено:

```text
python -m unittest discover -s tests -p test_diagnostics.py -v
Ran 2 tests ... OK
python -m compileall -q scripts/build_manifest.py perekup/diagnostics.py run.py
# passed
python scripts/build_manifest.py --iscc /tmp/nonexistent
# exit 1: A native Windows host and actual Inno Setup compiler are required
```

Проверены сохранность существующего пользовательского файла и отказ перезаписывать существующий отчёт. PowerShell/Inno синтаксис и frozen EXE здесь не исполнялись. Общий протокол тестов ведётся отдельно CTO.

## Безопасная инвентаризация целевого ноутбука

[windows-inventory.ps1](../scripts/windows-inventory.ps1) работает средствами Windows PowerShell без Python, установки, административных прав и сетевых запросов. Собирает ОС/разрядность, CPU, объём RAM, GPU/драйвер, свободное место фиксированных дисков. Не собирает токены, пароли, серийные номера, имя владельца или список файлов. Единственное изменение — новый JSON по указанному пути, существующий файл не заменяется. Опционально вызывает найденный `nvidia-smi.exe` только с запросом модели, памяти и драйвера; тайм-аут 10 секунд, можно полностью отключить `-SkipNvidiaSmi`. Это не нагрузочный тест и не подтверждение совместимости моделей.

```powershell
.\scripts\windows-inventory.ps1 -OutputPath .\perekup-windows-inventory.json
```

Если политика PowerShell запрещает запуск, не требуется отключать её глобально. Этот шаг остаётся блокером до допустимого запуска/предоставления характеристик владельцем. Перед передачей JSON владелец может просмотреть его. `AdapterRAM` имеет 32-битное ограничение, может ошибаться на GPU >4 ГБ и не принимается за подтверждённую VRAM; отдельно сохраняется вывод NVIDIA при наличии. Windows-скрипт подготовлен и прочитан, но в этой Linux-сессии не исполнен.

## Лицензии и официальные источники

08.12.2026 прочитаны метаданные конкретных версий `https://pypi.org/pypi/ИМЯ/ВЕРСИЯ/json`, в том числе SHA256 wheels, а также:

- https://raw.githubusercontent.com/pyinstaller/pyinstaller/v6.11.1/COPYING.txt — GPL с отдельным исключением для упаковки/распространения программ; тексты и исключение должны оставаться в поставке. Страница `https://pyinstaller.org/en/v6.11.1/license.html` дала HTTP 403; использован официальный репозиторий.
- https://jrsoftware.org/isdl.php и https://jrsoftware.org/files/is6-whatsnew.htm — официальные страницы Inno; это не подтверждает установку компилятора в текущей среде.
- https://raw.githubusercontent.com/ollama/ollama/main/LICENSE — текущий runtime MIT; ветка main не является закреплённой поставляемой версией. В комплекте runtime отсутствует.

По данным PyPI altgraph/pefile MIT, pywin32-ctypes BSD-3-Clause; у части пакетов поле License не заполнено, поэтому итоговый build собирает реальные вложенные тексты, а не угадывает лицензию. Перед продуктовой поставкой проверить точные CPython/Tcl/Tk/DLL, PyInstaller bootloader exception, hooks и Inno, включить notices всех реально распространяемых компонентов. Лицензия runtime Ollama не определяет лицензию весов. Ни один файл модели не выбран и не лицензирован для распространения этим изменением.

## Шлюз выпуска

Нет переключателя, который превращает инженерную оболочку в финальный продукт. До продуктового setup обязательны фактические доказательства A01–A35 из ACCEPTANCE.md: чистые Windows 10/11 x64 без Python, GUI/установка/обновление/откат/удаление с сохранением данных; полный локальный runtime/модели/лицензии/хеши и замеры целевого ноутбука; разрешённые площадки и диалог до конкретной цены; VK владельца, голос и vision; сеть РФ; аварийное восстановление; настоящие 168 часов; независимый аудит. Блокер любой обязательной строки запрещает объявление готовности. Подпись текущей сборки отсутствует; антивирус не отключать.


## Продолжение: проверка installer lifecycle

Добавлен `scripts/build-lifecycle-test.ps1`, запускаемый CI после инженерной сборки. Он работает только на native Windows x64 в CI либо на явно обозначенной disposable test machine (`-DisposableTestMachine`), с уникальными временными каталогами и GUID AppId. Настоящие установка, HKCU-ключ приложения и данные владельца не выбираются тестом. Компилируются две **тестовые версии одного текущего кода** 0.3.0 и 0.3.1; это проверка replacement installer, а не миграции старого исходного кода.

Сценарий: synthetic SQLite с исходным сообщением, ценой 740 тыс., неотправленным черновиком, backup, profile preferences, fake secret sentinel и заметкой → установка → installed frozen smoke → upgrade → отказ установки в папку БД и через junction → отказ установки/удаления при удерживаемом kernel mutex приложения → uninstall → reinstall → installed frozen smoke → uninstall. После этапов сравниваются все байтовые SHA256 пользовательской fixture, выполняется SQLite integrity check и проверяется сохранность цены/черновика; проверяются registry DisplayVersion и удаление исполняемого файла/уникального uninstall-ключа. Каждый native процесс ограничен 60 секундами. Журналы, synthetic hash list, smoke и итоговый result.json сохраняются в `release/lifecycle`; неудача оставляет временную fixture для разбора. Скрипт отказывается перезаписывать существующее evidence.

```powershell
.\scripts\build-windows.ps1 -Python .venv\Scripts\python.exe
.\scripts\build-lifecycle-test.ps1 -Python .venv\Scripts\python.exe -DisposableTestMachine
.venv\Scripts\python.exe scripts/build_manifest.py --checksums
```

Inno использует реальный `AppMutex=Local\PerekupAIPro.App`, созданный приложением; обновление и удаление требуют закрытия работающего приложения. `CloseApplications=no` и `RestartApplications=no`: установка не принуждает процесс к завершению и не запускает его повторно. `PrepareToInstall` запрещает каталог стандартной/LOCALAPPDATA базы, каталог с `data.sqlite` и каталоги через reparse points. Инсталлятор не содержит wildcard удаления пользовательских данных. Сценарий не доказывает rollback бинарных файлов после сбоя замены или миграцию старой схемы — они остаются отдельными непройденными критериями. Работа native AppMutex/PrepareToInstall ещё требует фактического запуска Windows-сценария.

В этой Linux-сессии: **6 тестов fixture проходят**, включая сохранность при повторной проверке, обнаружение изменения SQLite/профиля, запрет reseed и отсутствие marker. `python -m compileall` и PowerShell parser проходят. Официальный portable PowerShell 7.4.6 (только инструмент разработчика в `/tmp`, не зависимость продукта) получен с GitHub PowerShell/PowerShell и сверен с `hashes.sha256`; SHA256 архива `6f6015203c47806c5cc444c19d8ed019695e610fbd948154264bf9ca8e157561`. С отключённой telemetry выполнен Parser.ParseFile для build-windows.ps1, build-lifecycle-test.ps1 и windows-inventory.ps1: все PASS. Это **не выполнение Windows lifecycle** и не проверка Inno компилятором. Текущие upstream AppMutex/SetupMutex/RemoveBackslashUnlessRoot справки прочитаны: `https://jrsoftware.org/ishelp/topic_setup_appmutex.htm`, `topic_setup_setupmutex.htm`, `topic_isxfunc_removebackslashunlessroot.htm`. FileGetAttr не найден в Pascal API; применён явный Win32 импорт GetFileAttributesW.

CI Actions дополнительно закреплены commit SHA, полученными из официальных GitHub refs 08.12.2026; checkout не сохраняет credential. SHA256SUMS теперь включает вложенные lifecycle artifacts, а не только файлы корня release. Inno 6.3.3 проверяется по native file version; CI разрешает downgrade предустановленного компилятора до закреплённой версии. Эти изменения не являются доказательством запуска CI.

### Offline bundle в инженерной упаковке

Опциональный `-ModelBundle PATH` проверяет `verify_bundle(PATH, 'windows-x64')`, копирует только перечисленные в bundle.json файлы плюс сам manifest в `dist/PerekupAI/model-bundle`, повторно сверяет staged package и включает его в установку. Build manifest фиксирует included/platform/model/digest/runtime и `inference_tested: false`. Без параметра явно записывается `included: false`; инженерная оболочка допустима, продуктовый релиз этим не разрешается. Данный hook сам не скачивает веса и не запускает модели. Зафиксированный текущим prepare-model-bundle пакет fallback Qwen3.5:0.8b не заменяет приёмку основной 9B, vision и голоса. Не включать Linux pack в Windows setup. Полный протокол inference ведётся отдельно ответственным за модели.

### Поиск native builder

Фактически проверено: рабочая ОС Debian 13/Linux, нет Wine, QEMU, `/dev/kvm` или Windows. Cloud Environment status описывает только текущую Linux-среду, его доступный API не выбирает Windows. Доступные Codex Tasks tools в этой сессии управляют attachments и не предоставляют зарегистрированный Windows executor. Git remote пуст; поиск доступных GitHub repositories по `PEREKUP` вернул пустой список. Поэтому workflow не отправлялся в чужой репозиторий и не запускался; платные VM/ресурсы не создавались. Доступный путь — предоставленная владельцем Windows или отдельно разрешённый подходящий Git repository с native Windows runner. Наличие portable Linux PowerShell не меняет этот блокер.
