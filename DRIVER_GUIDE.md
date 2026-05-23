# Инструкция по использованию `PostgresDriver`

Этот документ объясняет, как использовать модуль `postgres_driver.py` в проекте бронирования и во внешних проектах.

Класс драйвера: **`PostgresDriver`**. Псевдоним из ТЗ: **`PostgreSQLDriver`** (тот же класс).

## 1) Что делает драйвер

`PostgresDriver` — обёртка над `psycopg2`, которая даёт:

- подключение к БД через `.env`;
- контекстный менеджер (`with`) с авто-`commit` / `rollback`;
- универсальные CRUD-операции;
- утилиты для работы со схемой PostgreSQL;
- **`create_table_from_model()`** — автоматическое создание таблицы по Python-модели (dataclass), если таблицы ещё нет.

## 2) Установка зависимостей

В проекте должны быть:

- `psycopg2-binary`
- `python-dotenv`

```bash
pip install -r requirements.txt
```

## 3) Конфигурация `.env`

Создайте файл `.env` в корне проекта:

```env
DB_HOST=localhost
DB_PORT=5432
DB_NAME=test_db
DB_USER=postgres
DB_PASSWORD=your_password
```

## 4) Базовый шаблон использования

```python
from postgres_driver import PostgresDriver

with PostgresDriver() as db:
    row = db.fetch_one("SELECT version() AS version;")
    print(row)
```

`with` автоматически:

- открывает соединение в начале;
- делает `commit`, если ошибок не было;
- делает `rollback`, если произошла ошибка;
- закрывает соединение в любом случае.

## 5) Создание таблиц по модели (`create_table_from_model`)

Главный способ подготовить БД в этом проекте — передать **dataclass** из `models/` (например `User`, `RestaurantTable`, `Booking`).

### Как это работает

1. Драйвер проверяет, есть ли таблица (`_check_table_exists` / `table_exists`).
2. Если таблица **уже есть** — возвращает `False`, SQL не выполняется.
3. Если **нет** — анализирует поля класса через `inspect` и `dataclasses`, преобразует типы Python → PostgreSQL (`_python_type_to_postgres`) и выполняет `CREATE TABLE IF NOT EXISTS ...`.

### Сопоставление типов (кратко)

| Python (аннотация) | PostgreSQL |
|--------------------|------------|
| `int` (поле `id`) | `SERIAL PRIMARY KEY` |
| `int` (поле `user_id`, `table_id`) | `INTEGER` + `FOREIGN KEY` |
| `str` | `VARCHAR` (длина зависит от имени поля) |
| `bool` | `BOOLEAN` |
| `datetime` | `TIMESTAMPTZ` |
| `str \| None`, `Optional[str]` | тип + nullable |
| `Enum` | `VARCHAR(20)` |

Дополнительно подмешиваются метаданные из словаря `*_COLUMNS` в файле модели (`USERS_COLUMNS`, `BOOKINGS_COLUMNS` и т.д.): `UNIQUE`, точный `pg_type`, `references`.

Имя таблицы и схема берутся из констант модуля **`TABLE_NAME`** и **`SCHEMA`** (например в `models/user.py`).

### Пример для проекта бронирования

```python
import logging

from postgres_driver import PostgresDriver
from models.user import User
from models.restaurant_tables import RestaurantTable
from models.bookings import Booking

logging.basicConfig(level=logging.INFO)

with PostgresDriver() as db:
    # Порядок важен: bookings ссылается на users и restaurant_tables
    db.create_table_from_model(User)
    db.create_table_from_model(RestaurantTable)
    db.create_table_from_model(Booking)
```

Готовая функция — в `backend.py`: `init_database(db)`.

### Возвращаемое значение

- `True` — таблица **создана** в этом вызове;
- `False` — таблица **уже существовала**, создание пропущено.

### Логирование

Драйвер пишет в логгер `postgres_driver` (модуль `logging`):

- проверка существования таблицы;
- пропуск или создание;
- на уровне `DEBUG` — сгенерированный SQL.

```python
import logging
logging.basicConfig(level=logging.INFO)
```

### Альтернатива: модуль вместо класса

Можно передать **модуль** `models.user` (со словарём `USERS_COLUMNS`) — режим для обратной совместимости:

```python
import models.user as user_model

db.create_table_from_model(user_model)
```

### Другие методы схемы

| Метод | Назначение |
|-------|------------|
| `create_table_from_model(model, ...)` | Создать таблицу по dataclass или модулю, если её нет |
| `ensure_table_from_model(...)` | То же, что `create_table_from_model` (псевдоним) |
| `create_table(create_sql)` | Создать таблицу по готовому SQL |
| `table_exists(table, schema="public")` | Проверить существование таблицы |
| `list_tables(schema="public")` | Список таблиц в схеме |
| `get_table_columns(table, schema="public")` | Список колонок |
| `drop_table(table, ...)` | Удалить таблицу |
| `truncate_table(table, ...)` | Очистить таблицу |

Ручной DDL (если нужен полный контроль):

```python
from models.user import User, TABLE_NAME, SCHEMA
from postgres_driver import build_create_table_sql_from_model
import models.user as user_model

# Из dataclass (внутри драйвера — _generate_create_table_sql)
# Из модуля со словарём колонок:
sql = build_create_table_sql_from_model(user_model)
db.create_table(sql)
```

## 6) CRUD-методы

Имена таблиц и колонок экранируются через `sql.Identifier`. Значения в `WHERE` / `SET` — через плейсхолдеры `%s`.

### Create

```python
from models.user import TABLE_NAME

new_id = db.insert(
    TABLE_NAME,
    {
        "email": "alex@example.com",
        "password_hash": "...",
        "first_name": "Alex",
        "last_name": "Smith",
        "role": "client",
        "is_active": True,
    },
)
```

### Read

```python
all_rows = db.select("users")
filtered = db.select("users", where={"role": "client"}, limit=10)
```

### Update

```python
updated = db.update(
    "users",
    data={"is_active": False},
    where={"id": 1},
)
```

### Delete

```python
deleted = db.delete("users", where={"id": 1})
```

Удобно использовать `to_insert_dict()` / `to_update_dict()` из моделей:

```python
from models.user import UserCreate, TABLE_NAME

payload = UserCreate(
    email="ivan@mail.ru",
    password_hash="...",
    first_name="Иван",
    last_name="Петров",
).to_insert_dict()
db.insert(TABLE_NAME, payload)
```

## 7) Низкоуровневые методы

- `execute(query, params=None)` — DDL/DML без возврата строк;
- `fetch_one(query, params=None)` — одна строка как `dict`;
- `fetch_all(query, params=None)` — список `dict`.

## 8) Важно про транзакции

1. При использовании `with PostgresDriver() as db:` обычно не нужно вызывать `commit` вручную.
2. Без `with`: `connect()` → операции → `commit()` или `rollback()` → `close()`.

## 9) Типовой сценарий для проекта Booking

1. Настроить `.env` и установить зависимости.
2. Описать модели в `models/` (`User`, `RestaurantTable`, `Booking`).
3. При старте backend вызвать `create_table_from_model` для всех моделей **в правильном порядке** (users → restaurant_tables → bookings).
4. Работать с БД через CRUD и `to_insert_dict()` из dataclass.

```python
from postgres_driver import PostgresDriver
from backend import init_database

with PostgresDriver() as db:
    init_database(db)
    # дальше бизнес-логика
```

## 10) Типовой сценарий для внешнего проекта

1. Скопировать `postgres_driver.py` в проект.
2. Добавить зависимости в `requirements.txt`.
3. Создать `.env`.
4. Опционально — dataclass-модели с `TABLE_NAME`, `SCHEMA` и `*_COLUMNS`.
5. Использовать `with PostgresDriver() as db:` и `create_table_from_model(YourModel)`.

## 11) Где смотреть примеры

- Инициализация таблиц: `backend.py` (`init_database`).
- Описание полей и связей: `models/user.py`, `models/restaurant_tables.py`, `models/bookings.py`.
