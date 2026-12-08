# Продолжение 8c0001d: фактические проверки

08.12.2026. Релизный шлюз закрыт, целевой EXE отсутствует. Этот документ дополняет предыдущий TEST-REPORT, не заменяет историю требований.

## Воспроизведение и результаты

```sh
python -m unittest discover -s tests -v
/usr/bin/python3 -W error::ResourceWarning -m unittest discover -s tests -v
python -m compileall -q perekup scripts tests run.py
git diff --check
```

Linux x86_64, CPython 3.12.14 / системный Python 3.13. **162 / 162 теста OK**, 6.299 / 6.874 с. Файлы [3.12](evidence/2026-12-08-continuation-tests.txt), [3.13](evidence/2026-12-08-system-python-tests.txt). Compileall/diff прошли. В первом системном прогоне выявлены unclosed SQLite handles: context manager коммитит, но не закрывает connection. Исправлено в self-check, preservation fixture и ошибках открытия второй backup/restore connection. Добавлены проверки закрытия удерживаемых handles. На Windows такие утечки могли мешать удалению временной БД; native воспроизведение ещё не выполнено.

OS lifecycle проверен настоящими subprocess: второй владелец базы не запускается, `os._exit(17)` оставляет dirty marker, restart проверяет базу и ставит паузу, ошибочное завершение не получает clean. Windows msvcrt/mutex код не считается проверенным на Linux.

Batch import проверен на поздней ошибке: цена существующей карточки, история, новые карточки и задачи откатываются вместе. Карточка сделки/команда директора проверены на условиях, кредитной цене, устаревании, VIN, резервах, неизвестном и недоверенных текстах. VK только fake transport; живых отправок не было.

## Графический сценарий

В Cloud Desktop фактически запущен Tkinter GUI на отдельной synthetic базе. Встроенный Python/Tk 9 показывал кириллицу некорректно; системный Python 3.13/Tk 8.6 отрисовал её корректно. Исправлены высота таблицы/нижняя панель и слишком длинный messagebox директора: ограниченный по высоте Text с scrollbar и видимой кнопкой закрытия. Выполнены выбор карточки, локальная очередь, `сделка 1`, перезапуск и закрытие после работы очереди; session.json стал clean, данные остались. [Снимок](evidence/2026-12-08-gui-deal-card.png).

GUI smoke выполнен до последнего добавления model-bundle launcher/heartbeat; эти добавления проверены кодом/модульными сценариями, их Windows UI требует отдельного прогона. Нельзя считать Linux GUI приёмкой A28/A31.

## Измерения и модели

Heartbeat: собственный UUID/монотонные часы, разрыв >45 с и ошибки базы исключают успешное измерение; разные сеансы не суммируются, synthetic clock не проходит duration gate. [Реальное короткое измерение](evidence/2026-12-08-heartbeat-smoke.json): 0.209 с, 3 записи, база проверена, `duration_requirement_met=false`, `product_acceptance=false`. Никакой 168-часовой задачи на неполном продукте не запускалось.

[MODEL-VALIDATION](MODEL-VALIDATION.md) и JSON evidence содержат настоящие CPU inference, включая timeout и плохие ответы. 0.8B не принята; 4B — лишь узкий текстовый кандидат, три случая, полное коммерческое качество не принято. 9B/GPU/vision/голос не запускались. Реальные веса/manifest проверены повторно: [integrity](evidence/2026-12-08-model-integrity.json).

Независимое ревью выявило self-consistent forged runtime manifest: замена exe+hash в одном bundle.json могла пройти проверку. Исправлено закреплёнными в коде 47 Linux / 75 Windows per-file pins, есть regression. Windows ZIP 1 742 541 101 байт реально скачан и сверен official SHA256, файлы потоково хешированы без исполнения: [Windows pins](evidence/2026-12-08-windows-runtime-pins.json). Child environment ограничен, посторонние service tokens/loader overrides не передаются; ключ CPU API только в памяти/child env, не артефактах.

## Windows-поставка и незакрытые проверки

[BUILD-VALIDATION](BUILD-VALIDATION.md) описывает native recipe и изолированный install/upgrade/uninstall/reinstall test. PowerShell 7.4.6 действительно проверен по official SHA256; [3 parser PASS](evidence/2026-12-08-powershell-parser.json). При первом локальном повторе PowerShell не смог создать user data directory в read-only home; исправлена конфигурация XDG_DATA_HOME для инструмента разработчика, HOME не менялся. Это не установка PowerShell как зависимости продукта.

Inno compiler, frozen Windows EXE, чистые Windows 10/11, обновление/удаление/rollback, полный Windows model pack, живые площадки/VK, сеть РФ и 168 часов **не проверены**. Допустимых аккаунтов/сообщества нет; сообщения случайным продавцам и финансовые действия не выполнялись. Полный директор, голос, vision, экспертные/рыночные/юридические модули ещё не завершены. Число тестов не означает выполнения этих требований.

Первый необходимый внешний шаг — подключённая выделенная Windows x64 или явно разрешённый подходящий native runner. Git remote/такой executor в этой задаче не предоставлен. До реальных доказательств нельзя публиковать целевой `PEREKUP-AI-PRO-Setup.exe` как готовый продукт.
