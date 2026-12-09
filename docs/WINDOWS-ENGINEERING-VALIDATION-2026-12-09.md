# Инженерная Windows-сборка — 09.12.2026

**Это не принятый конечный PEREKUP AI PRO. Модели не включены.**

Файл: `PEREKUP-AI-PRO-Engineering-Setup.exe`, 11 971 128 байт, один EXE без внешних .bin; Python runtime включён PyInstaller.
SHA-256: `8e405a6a14be5bc439e1fdac5288889d99c724b21eef1a91b5213d209a739493`.
Исходная ревизия: `1c01349e4f07ea0f0085d0a60ee30633d9511d98`, working_tree_dirty=false.
CI: https://github.com/dmnz734p-hue/Perek_Ai/actions/runs/48219575002 — SUCCESS.

## Фактически проверено

Windows Server 2022 x64 (10.0.20348), CPython 3.12.8, PyInstaller 6.11.1, Inno Setup engine 6.3.3, SQLite 3.45.3, Tcl 8.6.15; PowerShell 7 в GitHub Actions.

- 166 unit tests PASS; Windows mutex, crash/restart и резервирование входят в этот прогон.
- Настоящий frozen self-check и GUI PASS на экране 1024×768: контролы видимы и не обрезаны; карточка показывает synthetic цену продавца 740 000 и потолок 760 000; директор открывает прокручиваемый отчёт; очередь сохраняет черновик; WM_DELETE_WINDOW дожидается потоков, пишет clean marker, данные открываются повторно.
- Тестовые installer версии 0.3.0→0.3.1: install→upgrade→uninstall→reinstall→uninstall PASS. Guards папки БД, junction и работающего приложения PASS. SHA256 synthetic DB/profile/fake-secret sentinel не изменились.
- **Точный скачиваемый EXE с production AppId** установлен в случайный каталог, основной установленный PerekupAI.exe совпал по SHA256 с проверенным dist; self-check/GUI PASS; удаление убрало EXE и uninstall registry entry. Помеченная synthetic база в настоящей стандартной папке Windows сохранила байтовые SHA256 после install/GUI/uninstall. Существующие installation/data заранее запрещены тестом. Хеш установщика не изменился.
- Скачанный artifact проверен по всем строкам SHA256SUMS. Внешних .bin в комплекте нет. Не выполнялись действия на маркетплейсах и финансовые операции, не использовались рабочие базы/секреты владельца.

Доказательства: [каталог CI evidence](https://github.com/dmnz734p-hue/Perek_Ai/tree/main/docs/evidence/windows-48219575002), включая lifecycle/result.json и delivery-install-installed-gui-smoke.json. Предыдущий PASS с разделённой упаковкой сохранён отдельно, он не подменяет эту проверку.

## Известные ограничения

Не выполнена матрица чистых Windows 10/11 x64 и DPI/оборудования владельца; Server 2022 не заменяет её. Нет фактического 168-часового прогона. Основная локальная модель, vision/голос, коммерческое качество переговоров, полноценный директор и живые разрешённые интеграции/VK не приняты. Веса/runtime модели в EXE отсутствуют. Старые схемы реальной базы, rollback после неудачной замены бинарников и полный лицензионный/security аудит поставки не закрыты. Побитовая воспроизводимость не заявляется: сохраняется рецепт и фактические версии/хеши. Единственный EXE проверен для текущего небольшого payload; упаковка многогигабайтного model bundle требует отдельной проверки. Установщик не подписан цифровой подписью.

## Возобновление

Не пересобирать этот файл ради повторения PASS. Для следующего этапа нужна чистая целевая Windows 10/11 x64: сначала безопасный scripts/windows-inventory.ps1, затем матрица docs/ACCEPTANCE.md. Windows harness запускать через PowerShell 7 на отдельной disposable машине. Изменения приложения требуют новой сборки/хеша и соответствующих проверок. Конечное имя PEREKUP-AI-PRO-Setup.exe до полной приёмки не присваивать.

## Выдача файла

Фактический проверенный EXE сохранён в `/workspace/PEREKUP-AI-PRO/release/PEREKUP-AI-PRO-Engineering-Setup.exe`; рядом `.sha256`. Открыть ссылку на файл в исходном чате и использовать Save as… в поддерживаемом клиенте. Файл повторно прочитан как Windows PE, SHA256 совпал с native lifecycle result. Загрузка в GitHub Releases через текущую связь вернула HTTP401 от uploads.github.com; публичной release-ссылки нет, настройки доступа не менялись. GitHub Actions artifact остаётся доступен по ссылке CI.
