# Локальная модель и offline-комплект — 08.12.2026

Это доказательства реально выполненного локального inference и выявленных ограничений, **не приёмка модели, Windows или конечного продукта**. Основная 9B, голос и vision здесь не тестировались. Fallback 0.8B по качеству переговорного вопроса **не принят**.

## Фактически получено

В текущей Linux x64 CPU-среде (quota 2 CPU, без GPU) получен официальный Ollama v0.40.21 и Qwen3.5:0.8b. Исходный tar.zst 1 678 084 821 байт проверен опубликованным GitHub SHA256 `cd138f8e33433ad7d5c227859e7dc04f6333e69fb1ad1729da5d972602064d7b`. Извлечены только CPU-бинарники/библиотеки и upstream license texts, около 107 МБ, без CUDA/Vulkan. Модель/projector/draft/config/template/params/license скачаны из официального registry и проверены по SHA256 каждого blob.

Манифест модели: `de63045f29755d4721c09d54c9b45c2dadb644f4fd7d604d4cac90d96049971c`. Основной GGUF blob: `889ea3b9143cdc32146c7d530ce5f3d452ec18069086f6f4167ce9ae72a9691f`, 811 843 520 байт. Весь проверенный pack около 1.4 ГБ, 57 файлов, хранится локально в `models/offline-smoke`, исключён из Git. Секретов, приватных ключей и диалогов продавцов в pack нет.

Официальные источники: https://github.com/ollama/ollama/releases/tag/v0.40.21 ; https://ollama.com/library/qwen3.5:0.8b ; https://registry.ollama.ai/v2/library/qwen3.5/manifests/0.8b ; https://raw.githubusercontent.com/ollama/ollama/v0.40.21/LICENSE ; https://raw.githubusercontent.com/ollama/ollama/v0.40.21/docs/faq.mdx . Runtime MIT, модельный license blob Apache-2.0; upstream notices сохранены. Это не полный аудит лицензий будущего GPU/Windows-комплекта.

## Настоящие испытания, включая неудачи

1. Официальный `ollama serve` отказал при создании `/home/agent/.ollama/id_ed25519`: домашняя директория здесь физически read-only. Точечное filesystem grant не помогло. HOME не переопределялся, приватные ключи не читались и не включались в pack. Это ограничение данной среды, а не проверенный дефект Windows.
2. Официальный CPU `lib/ollama/llama-server` из того же проверенного runtime запустился на loopback 11435. Первый длинный JSON-запрос превысил 90 с: [фактический timeout](evidence/2026-12-08-fallback-real-inference.json).
3. Через **адаптер приложения** `draft_local(..., backend='llama_cpp', api_key=runtime.api_key)` выполнен настоящий inference: старт 7.251 с, запрос 12.644 с. Но 0.8B повторила цену и уже известную кузовную информацию: [результат и quality_accepted=false](evidence/2026-12-08-fallback-application-inference.json).
4. После удаления цены из контекста вопросного draft и сокращения fallback-промпта: старт 6.875 с, inference 5.018 с. Модель просто повторила ответ продавца вместо вопроса: [результат](evidence/2026-12-08-fallback-guarded-inference.json). Такое содержимое теперь отклоняет question-only guard. Это **не прошедший тест качества**, несмотря на работающий inference/JSON.

Результат: возможность реального локального inference подтверждена. Надёжность переговорщика 0.8B не подтверждена и в этих случаях опровергнута. Нужны 4B/9B на целевом Windows/GPU и содержательный корпус переговоров. Нельзя заменять это утверждением «локальные модели готовы».

## Реализованный runtime и границы

- `perekup/model_bundle.py`: строгая проверка platform/версии/runtime source pin/всех зарегистрированных файлов/манифеста и blob модели; запрет traversal/symlink/незарегистрированных файлов, запуск только фиксированного bundled executable. Манифест без цифровой подписи даёт контроль целостности, но не независимую криптографическую аутентификацию всей поставки.
- `BundledRuntime(bundle, state_dir, backend=None)` выбирает Ollama для Windows, llama.cpp для Linux; backend можно указать явно. `.model`, `.backend`, `.api_key` передаются адаптеру. `.start()` проверяет комплект, отказывается занимать уже занятый порт; `.stop()` останавливает только свой `Popen`, никогда не чужой Ollama. Dynamic state/logs вне папки комплекта.
- Только localhost 11434/11435, `OLLAMA_NO_CLOUD=1`, один model slot/inference; никаких runtime download, shell-команд модели или произвольных endpoints. CPU runner без web UI, ограниченный CORS, случайный ключ API только в памяти/child env (не CLI, не файлы и не артефакты). Системные proxy/HTTP redirects отключены для запросов приложения.
- `draft_local`: installed-model preflight, 90-секундный timeout, response size cap, завершённый JSON по схеме, сохранение фактически отправленной истории и исключение неотправленных черновиков. Цена не передаётся для вопросного draft. Суммы/цифры/явные обещания и текст без одного законченного вопроса отклоняются программно. Это консервативная проверка, а не полное семантическое доказательство отсутствия обещаний/повторов. Проверка владельцем обязательна.
- `local_status` не заявляет, что произвольный уже запущенный системный Ollama отключил cloud: возвращает `cloud_disabled_verified=false`. У owned bundle флаг контролируется launcher. Основные 4B/9B/27B разрешены прежним Ollama-адаптером, но здесь не запускались. CPU fallback не выбирается вместо них молча.

## Подготовка offline pack разработчиком

```bash
python scripts/prepare-model-bundle.py --platform linux-x64 --output models/NEW-offline-smoke
# На build-машине с достаточным диском, подготовка Windows файлами без установки:
python scripts/prepare-model-bundle.py --platform windows-x64 --output models/NEW-windows-bundle
```

Вторая команда подготовлена, но здесь не выполнялась. Windows официальный zip pinned SHA256 `fa72024c5efea1161a595d09838e045f2a100feb8ab0c01f4d5b3c9d92c64130`, 1 742 541 101 байт. Перед распаковкой проверяются размер/SHA256; output обязан отсутствовать, путь архива проверяется. При ошибке удаляется только вновь созданный output. Поддерживается `--runtime-archive PATH` для локального ранее скачанного official archive; хеш всё равно обязателен. Конечный пользователь не должен запускать эти команды или вручную устанавливать Python: это путь подготовки данных для будущего Windows setup.

Windows pack по-прежнему содержит только неподтверждённую по качеству 0.8B fallback. Финальный комплект требует принятой основной модели, подтверждённых Windows runtime/DLL/GPU, лицензий, контрольных сумм, защиты секретов и фактической приёмки.

## Повторяемые unit-тесты

`python -m unittest discover -s tests -p test_llm.py -v` — 11 PASS.

`python -m unittest discover -s tests -p test_model_bundle.py -v` — 10 PASS.

Они используют явно синтетические минимальные fixtures/mocks: схемы, повторы/лимиты, недопустимый backend/endpoint, отсутствие загрузки модели, redaction ошибок, question-only guard, actual bad fallback output regression, hash/пути/symlink/extra files, owned-process shutdown и локальная auth-конфигурация. Реальный inference подтверждается отдельными JSON выше, а не этими mocks. `compileall` и `git diff --check` прошли.

## Продолжение: реальные 4B проверки и runtime authenticity

После исходных 0.8B результатов получен **только текстовый кандидат Qwen3.5:4b** из официального registry. Повторные загрузки не выполнялись после перезапуска среды: уже скачанные файлы проверены заново. Закреплённый манифест `d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04`, GGUF `a9d0a3e1d8c91732a3812becd31f8d4a8ff57414903f226306069f0437e2ac50`, 2 648 593 216 байт. Config/template/params/license также проверены. Projector 675 МБ намеренно не загружен: **vision отсутствует и не тестировался**. Данные в `models/qwen35-4b-text` исключены из Git. 9B не загружалась и не проверялась.

Три реальных русских случая на CPU:

| Проверка | Старт / inference | Наблюдаемый результат |
|---|---|---|
| Первичная проверка точных весов официальным CPU runner | 8.361 с / 14.997 с | JSON, 19 completion tokens: «Какие юридические документы подтверждают право собственности на этот автомобиль?» |
| Адаптер приложения, неизвестны собственник/документы | общий старт 11.896 с / 11.346 с | «Есть ли в наличии оригинальные запчасти для ремонта дверей?» |
| Адаптер приложения, условная цена продавца | уже запущен / 9.341 с | «Есть ли у вас возможность провести проверку двигателя на месте?» |

Доказательства: [первичная проверка 4B](evidence/2026-12-08-4b-initial-inference.json), [два случая через draft_local](evidence/2026-12-08-4b-application-cases.json). Это завершённый реальный inference/JSON, а не fake transport. Веса были отдельно проверены до расширения CPU-адаптера с 0.8B на закреплённый 4B-кандидат. Оба application-ответа прошли schema/question/суммовые guard. Они содержательно относятся к автомобилю, однако не приоритизировали документы и уточнение условий цены. Поэтому **коммерческое качество корпуса, полноценные переговоры и Windows не приняты**. Три примера не доказывают ни пригодность к автономии, ни соблюдение всех требований.

Узкий API кандидата:

```python
runtime = BundledRuntime(bundle_dir, state_dir, backend='llama_cpp',
                         candidate_dir='models/qwen35-4b-text')
runtime.start()
draft_local(listing, history, model=runtime.model,
            backend=runtime.backend, api_key=runtime.api_key)
runtime.stop()
```

`verify_text_candidate` принимает только известные 4B pins и отдельную текстовую структуру. Исходные 0.8B bundle pins сохранены; silent replacement основной модели не добавлен. Воспроизводимая подготовка новым developer script mode:

```bash
python scripts/prepare-model-bundle.py --text-candidate qwen3.5:4b --output models/NEW-4b-text
```

Необходимы место под веса и минимум 500 МиБ остатка; существующий output не меняется. Это developer-подготовка, а не требование к конечному пользователю устанавливать Python.

**Исправление доверия к runtime:** одной самосогласованной пары `bundle.json` + подменённый executable недостаточно. В `perekup/runtime_pins.py` закреплены 47 точных SHA256 официальных Linux CPU-файлов, ранее извлечённых только после проверки опубликованного SHA256 архива. Проверяется полный набор этих файлов. Подмена runtime с одновременным пересчётом хеша в манифесте теперь отклоняется. Cached Linux archive удалён после повторной проверки его SHA256 для освобождения места; извлечённые проверенные файлы сохранены.

Позднее в этом же цикле получен официальный Windows ZIP v0.40.21 (1 742 541 101 байт), сверен опубликованный SHA256 `fa72024c5efea1161a595d09838e045f2a100feb8ab0c01f4d5b3c9d92c64130`; прямо из проверенного ZIP потоково вычислены и внесены в код pins всех 75 файлов (2 398 723 599 байт без сжатия). Доказательство: `docs/evidence/2026-12-08-windows-runtime-pins.json`. Windows preparation теперь имеет доверенные per-file pins; полная распаковка/подготовка Windows pack здесь не выполнялась из-за остатка места, и ни один Windows binary не запускался. Это устраняет искусственную блокировку подготовки, но не подтверждает совместимость DLL/GPU, native inference или установку.

Child environment теперь ограничен системными переменными, необходимыми ОС/локальному runtime. Посторонние service tokens и LD_PRELOAD/аналогичные overrides не наследуются; generated CPU API key остаётся только в памяти/child env. HOME сохраняет системное значение, не переопределяется.

Обновлённые проверки: 11 `test_llm.py` + 14 `test_model_bundle.py` проходят. Добавлены регрессии подмены runtime вместе с манифестом, отсутствия trusted platform pins, отдельного text-only candidate и ограничения child environment. Compileall и diff-check прошли. Это не замена native Windows, 9B/vision/голоса и сквозной приёмки с живыми каналами.

Установленный `model-bundle` приложение может запускать по кнопке черновика без ручной установки runtime. Текущая 0.8B ветка явно экспериментальная, требует отдельного подтверждения в интерфейсе и не выбирается как принятый переговорщик. Owned child останавливается при закрытии приложения после завершения AI-потока. Интеграция этого пути в Windows GUI остаётся непроверенной.
