"""Read local listing exports; no network access or side effects."""
import csv
import io
import json
import re
from pathlib import Path

REQUIRED = {"source", "external_id", "title", "price"}
OPTIONAL = ("url", "region", "seller_type", "vin")
ALIASES = {
    "источник": "source", "id": "external_id", "автомобиль": "title",
    "цена": "price", "ссылка": "url", "регион": "region",
    "тип продавца": "seller_type", "vin": "vin",
}
LIMIT = 16 * 1024 * 1024
MAX_ROWS = 10000


def _csv_rows(content):
    first_line = content.split("\n", 1)[0].strip()
    candidates = []
    for delimiter in (";", ",", "\t"):
        try:
            fields = next(csv.reader([first_line], delimiter=delimiter, strict=True), [])
        except csv.Error:
            continue
        keys = [ALIASES.get(field.strip().casefold(), field.strip().casefold()) for field in fields]
        if len(set(keys)) == len(keys) and REQUIRED <= set(keys) <= REQUIRED | set(OPTIONAL):
            candidates.append((delimiter, keys))
    if len(candidates) != 1:
        raise ValueError("CSV: проверьте заголовок. Нужны Источник, ID, Автомобиль и Цена.")
    delimiter, keys = candidates[0]
    reader = csv.reader(io.StringIO(content, newline=""), delimiter=delimiter, strict=True)
    next(reader)
    seen, rows = set(), []
    try:
        for record in reader:
            if not any(value.strip() for value in record):
                continue
            line = reader.line_num
            if len(record) != len(keys) or len(rows) >= MAX_ROWS:
                raise ValueError(f"CSV, строка {line}: неверное число полей или больше 10 000 карточек")
            row = {k: v.strip() for k, v in zip(keys, record) if v.strip() or k in REQUIRED}
            if not all(row[k] for k in REQUIRED):
                raise ValueError(f"CSV, строка {line}: заполните четыре обязательных поля")
            price = re.sub(r"[ \u00a0\u202f]", "", row["price"]).removesuffix("₽")
            if not re.fullmatch(r"[0-9]{1,10}", price) or int(price) <= 0:
                raise ValueError(f"CSV, строка {line}: цена должна быть целым числом рублей")
            row["price"] = int(price)
            key = row["source"], row["external_id"]
            if key in seen:
                raise ValueError(f"CSV, строка {line}: повтор уже указанного объявления")
            seen.add(key)
            rows.append(row)
    except csv.Error as exc:
        raise ValueError(f"CSV, строка {reader.line_num}: неверный формат строки") from exc
    return rows


def read_import(path):
    path = Path(path)
    suffix = path.suffix.casefold()
    if suffix not in (".csv", ".json"):
        raise ValueError("Выберите файл CSV или JSON")
    with path.open("rb") as file:
        raw = file.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("Файл больше 16 МБ")
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Сохраните файл в кодировке UTF-8") from exc
    if suffix == ".csv":
        return _csv_rows(content)
    rows = json.loads(content)
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise ValueError("Ожидается список до 10 000 карточек")
    return rows
