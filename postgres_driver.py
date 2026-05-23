"""
Переиспользуемый драйвер PostgreSQL для внешних проектов.

Модуль инкапсулирует подключение к БД, выполнение SQL-запросов
и типовые CRUD-операции без привязки к конкретной бизнес-логике.
Параметры подключения читаются из переменных окружения (файл .env).
"""

from __future__ import annotations

import dataclasses
import enum
import inspect
import logging
import os
import sys
import types
from datetime import date, datetime
from typing import Any, Iterable, Sequence, Union, get_args, get_origin, get_type_hints

import psycopg2  # Синхронный клиент PostgreSQL для Python
from dotenv import load_dotenv  # Загрузка переменных из .env в os.environ
from psycopg2 import sql  # Безопасная сборка SQL с экранированием идентификаторов
from psycopg2.extensions import connection as PgConnection  # Тип объекта соединения

# Имена таблиц и схем — как в models/*.py (для доменного CRUD ниже)
from models.bookings import SCHEMA as BOOKINGS_SCHEMA, TABLE_NAME as BOOKINGS_TABLE
from models.restaurant_tables import (
    SCHEMA as RESTAURANT_TABLES_SCHEMA,
    TABLE_NAME as RESTAURANT_TABLES_TABLE,
)
from models.user import SCHEMA as USERS_SCHEMA, TABLE_NAME as USERS_TABLE

# Логгер модуля: сообщения о создании таблиц видны при настройке logging в приложении
logger = logging.getLogger(__name__)

# Сопоставление префикса колонки *_id с именем таблицы для FOREIGN KEY
_FK_TABLE_BY_ID_PREFIX: dict[str, str] = {
    "user": "users",
    "table": "restaurant_tables",
}


def _parse_references(reference: str) -> tuple[str, str]:
    """
    Разобрать ссылку вида ``users(id)`` в (имя_таблицы, имя_колонки).

    Args:
        reference: строка из ColumnSpec["references"] в модели (например bookings).

    Raises:
        ValueError: если формат не ``table(column)``.
    """
    reference = reference.strip()
    if "(" not in reference or not reference.endswith(")"):
        raise ValueError(
            f"Invalid references format: {reference!r}. Expected 'table(column)'."
        )
    table, column = reference[:-1].split("(", 1)
    table = table.strip()
    column = column.strip()
    if not table or not column:
        raise ValueError(
            f"Invalid references format: {reference!r}. Expected 'table(column)'."
        )
    return table, column


def _analyze_field_type(annotation: Any) -> tuple[Any, bool]:
    """
    Разобрать аннотацию поля dataclass: вернуть «внутренний» тип и признак NULL.

    Обрабатывает Optional[T], T | None и Union[T, None] из typing.
    """
    if annotation is type(None):
        return Any, True

    origin = get_origin(annotation)
    # Python 3.10+: str | None даёт types.UnionType
    if origin is Union or isinstance(annotation, types.UnionType):
        args = get_args(annotation)
        nullable = type(None) in args
        inner_args = [arg for arg in args if arg is not type(None)]
        if len(inner_args) == 1:
            return inner_args[0], nullable
        if not inner_args:
            return Any, nullable
        return annotation, nullable

    return annotation, False


def _python_type_to_postgres(python_type: Any, *, field_name: str) -> str:
    """
    Сопоставить тип Python с типом колонки PostgreSQL.

    Args:
        python_type: аннотация поля после снятия Optional (например str, int, datetime).
        field_name: имя поля — для уточнения длины VARCHAR и особых случаев.

    Returns:
        Фрагмент SQL-типа, например ``VARCHAR(255)`` или ``TIMESTAMPTZ``.
    """
    # Enum (в т.ч. str Enum) храним как короткую строку
    if isinstance(python_type, type) and issubclass(python_type, enum.Enum):
        return "VARCHAR(20)"

    if python_type is int:
        return "INTEGER"

    if python_type is bool:
        return "BOOLEAN"

    if python_type in (datetime, date):
        return "TIMESTAMPTZ"

    if python_type is float:
        return "DOUBLE PRECISION"

    if python_type is str or python_type is Any:
        # Подбираем разумную длину VARCHAR по имени поля
        if field_name in ("email", "password_hash"):
            return "VARCHAR(255)"
        if field_name in ("first_name", "last_name", "label"):
            return "VARCHAR(100)"
        if field_name in ("role", "zone", "status"):
            return "VARCHAR(20)"
        if field_name == "phone":
            return "VARCHAR(30)"
        if field_name == "notes":
            return "TEXT"
        return "VARCHAR(255)"

    # Неизвестный тип — безопасный запасной вариант
    logger.warning(
        "Неизвестный тип %r для поля %r — используется TEXT.",
        python_type,
        field_name,
    )
    return "TEXT"


def _format_default_sql(value: Any) -> str:
    """
    Преобразовать значение по умолчанию из Python в фрагмент SQL DEFAULT.

    Строки экранируются одинарными кавычками; bool → TRUE/FALSE.
    """
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, enum.Enum):
        return f"'{value.value}'"
    if isinstance(value, str):
        escaped = value.replace("'", "''")
        return f"'{escaped}'"
    if isinstance(value, (int, float)):
        return str(value)
    if value is None:
        return "NULL"
    return f"'{value}'"


def _infer_foreign_key_reference(field_name: str) -> str | None:
    """
    Для колонки ``user_id`` / ``table_id`` вернуть строку ``users(id)`` для REFERENCES.

    Returns:
        None, если поле не похоже на внешний ключ.
    """
    if not field_name.endswith("_id") or field_name == "id":
        return None

    prefix = field_name[: -len("_id")]
    parent_table = _FK_TABLE_BY_ID_PREFIX.get(prefix)
    if parent_table is None:
        # Общее правило: user -> users (добавляем s)
        parent_table = f"{prefix}s"
    return f"{parent_table}(id)"


def _resolve_model_table_metadata(
    model: type[Any] | types.ModuleType,
    *,
    table_name: str | None,
    schema: str | None,
) -> tuple[str, str]:
    """
    Определить имя таблицы и схему из класса, модуля или явных аргументов.

    Приоритет: аргументы метода → атрибуты класса → константы модуля models/*.py.
    """
    module: types.ModuleType | None = None
    if isinstance(model, types.ModuleType):
        module = model
    elif inspect.isclass(model):
        module = sys.modules.get(model.__module__)

    resolved_table = table_name
    resolved_schema = schema

    if resolved_table is None:
        if inspect.isclass(model):
            resolved_table = getattr(model, "TABLE_NAME", None)
        if resolved_table is None and module is not None:
            resolved_table = getattr(module, "TABLE_NAME", None)
        if resolved_table is None and inspect.isclass(model):
            # User -> users (простое правило по имени класса)
            name = model.__name__
            resolved_table = f"{name[0].lower()}{name[1:]}s"

    if resolved_schema is None:
        if inspect.isclass(model):
            resolved_schema = getattr(model, "SCHEMA", None)
        if resolved_schema is None and module is not None:
            resolved_schema = getattr(module, "SCHEMA", "public")
        if resolved_schema is None:
            resolved_schema = "public"

    if not resolved_table:
        raise ValueError("Не удалось определить имя таблицы. Укажите table_name явно.")

    return resolved_table, resolved_schema


def _get_module_column_overrides(model_class: type[Any]) -> dict[str, dict[str, Any]]:
    """
    Подгрузить USERS_COLUMNS / BOOKINGS_COLUMNS из модуля модели, если есть.

    Переопределения из *_COLUMNS дополняют вывод по аннотациям (UNIQUE, точный pg_type).
    """
    module = sys.modules.get(model_class.__module__)
    if module is None:
        return {}

    for attr_name in dir(module):
        if not attr_name.endswith("_COLUMNS"):
            continue
        columns = getattr(module, attr_name, None)
        if isinstance(columns, dict):
            logger.debug(
                "Для модели %s используются переопределения из %s.%s",
                model_class.__name__,
                module.__name__,
                attr_name,
            )
            return columns
    return {}


def _dataclass_field_to_column_spec(
    field: dataclasses.Field[Any],
    *,
    schema: str,
    overrides: dict[str, Any],
    resolved_annotation: Any | None = None,
) -> dict[str, Any]:
    """
    Построить ColumnSpec для одного поля dataclass по аннотации и значению по умолчанию.

    Args:
        resolved_annotation: тип из get_type_hints(); если None — берётся field.type.
    """
    inner_type, optional_nullable = _analyze_field_type(
        resolved_annotation if resolved_annotation is not None else field.type
    )
    column_name = field.name

    # Поле id с типом int → SERIAL PRIMARY KEY
    if column_name == "id" and inner_type is int:
        spec: dict[str, Any] = {
            "pg_type": "SERIAL",
            "nullable": False,
            "primary_key": True,
        }
    elif fk_ref := _infer_foreign_key_reference(column_name):
        # user_id, table_id → INTEGER + FOREIGN KEY
        spec = {
            "pg_type": "INTEGER",
            "nullable": not optional_nullable,
            "references": fk_ref,
        }
    else:
        spec = {
            "pg_type": _python_type_to_postgres(inner_type, field_name=column_name),
            "nullable": optional_nullable,
        }

    # Значение по умолчанию из dataclass field(...)
    if field.default is not dataclasses.MISSING and field.default is not None:
        if not (isinstance(field.default, str) and field.default == ""):
            spec["default"] = _format_default_sql(field.default)
    elif field.default_factory is not dataclasses.MISSING:
        # Фабрики (list, dict) в БД не задаём — только простые скаляры
        try:
            sample = field.default_factory()
            if isinstance(sample, (str, int, float, bool)) or isinstance(sample, enum.Enum):
                spec["default"] = _format_default_sql(sample)
        except TypeError:
            pass

    # Спец. значения для типичных полей без default в классе User
    if column_name == "created_at" and "default" not in spec:
        spec["default"] = "NOW()"
        spec["nullable"] = False
    if column_name == "updated_at" and "default" not in spec:
        spec["default"] = "NOW()"
        spec["nullable"] = False

    # Слияние с USERS_COLUMNS и т.п. из модуля (приоритет у файла модели)
    if column_name in overrides:
        spec.update(overrides[column_name])

    return spec


def _generate_create_table_sql(
    model_class: type[Any],
    *,
    table_name: str,
    schema: str = "public",
    if_not_exists: bool = True,
    on_delete: str = "RESTRICT",
) -> str:
    """
    Сгенерировать SQL CREATE TABLE по полям dataclass (через inspect / dataclasses).

    Анализирует аннотации типов в конструкторе модели (например класс User),
    преобразует типы Python → PostgreSQL и собирает DDL.

    Args:
        model_class: dataclass-модель (User, Booking, RestaurantTable).
        table_name: имя таблицы в БД.
        schema: схема PostgreSQL.
        if_not_exists: добавить IF NOT EXISTS.
        on_delete: поведение ON DELETE для внешних ключей.

    Returns:
        Текст SQL-запроса CREATE TABLE.
    """
    if not dataclasses.is_dataclass(model_class):
        raise TypeError(
            f"{model_class!r} не является dataclass. "
            "Передайте класс модели с @dataclass (например User)."
        )

    overrides = _get_module_column_overrides(model_class)
    # Только поля, участвующие в __init__ (конструкторе)
    fields = [f for f in dataclasses.fields(model_class) if f.init]

    if not fields:
        raise ValueError(f"У модели {model_class.__name__} нет полей для создания таблицы.")

    # Раскрываем аннотации (str | None, int, datetime), т.к. в моделях часто
    # используется ``from __future__ import annotations`` — без этого типы приходят как строки.
    try:
        resolved_hints = get_type_hints(model_class)
    except Exception as exc:
        logger.warning(
            "get_type_hints(%s) не удался (%s), используются сырые аннотации полей.",
            model_class.__name__,
            exc,
        )
        resolved_hints = {}

    logger.debug(
        "Генерация DDL для %s.%s: поля %s",
        schema,
        table_name,
        [f.name for f in fields],
    )

    column_lines = [
        _format_column_sql(
            field.name,
            _dataclass_field_to_column_spec(
                field,
                schema=schema,
                overrides=overrides,
                resolved_annotation=resolved_hints.get(field.name, field.type),
            ),
            schema=schema,
            on_delete=on_delete,
        )
        for field in fields
    ]

    exists_clause = "IF NOT EXISTS " if if_not_exists else ""
    body = ",\n    ".join(column_lines)
    return (
        f"CREATE TABLE {exists_clause}{schema}.{table_name} (\n"
        f"    {body}\n"
        f");"
    )


def _find_columns_dict(model: types.ModuleType, columns_attr: str | None) -> dict[str, dict[str, Any]]:
    """
    Найти в модуле словарь колонок (USERS_COLUMNS, BOOKINGS_COLUMNS и т.д.).

    Args:
        model: модуль models/user.py, models/bookings.py и т.п.
        columns_attr: явное имя атрибута; если None — первый *_COLUMNS в модуле.

    Raises:
        ValueError: если словарь колонок не найден.
    """
    if columns_attr is not None:
        columns = getattr(model, columns_attr, None)
        if not isinstance(columns, dict):
            raise ValueError(
                f"Model {model.__name__!r} has no dict attribute {columns_attr!r}."
            )
        return columns

    found: list[tuple[str, dict[str, Any]]] = []
    for name in dir(model):
        if not name.endswith("_COLUMNS"):
            continue
        value = getattr(model, name, None)
        if isinstance(value, dict):
            found.append((name, value))

    if len(found) == 1:
        return found[0][1]
    if len(found) > 1:
        names = ", ".join(item[0] for item in found)
        raise ValueError(
            f"Model {model.__name__!r} has several column dicts ({names}). "
            "Pass columns_attr explicitly."
        )
    raise ValueError(
        f"Model {model.__name__!r} has no *_COLUMNS dict "
        "(expected e.g. USERS_COLUMNS)."
    )


def _format_column_sql(
    column_name: str,
    spec: dict[str, Any],
    *,
    schema: str,
    on_delete: str = "RESTRICT",
) -> str:
    """
    Собрать одну строку определения колонки для CREATE TABLE.

    Используется и для словаря *_COLUMNS, и для полей dataclass после преобразования типов.
    """
    pg_type = spec.get("pg_type", "TEXT")

    if spec.get("primary_key") and pg_type.upper() == "SERIAL":
        return f"{column_name} SERIAL PRIMARY KEY"

    parts = [column_name, pg_type]

    if spec.get("primary_key"):
        parts.append("PRIMARY KEY")
    if spec.get("nullable") is False:
        parts.append("NOT NULL")
    if spec.get("unique"):
        parts.append("UNIQUE")

    default = spec.get("default")
    if default is not None:
        parts.append(f"DEFAULT {default}")

    references = spec.get("references")
    if references:
        ref_table, ref_column = _parse_references(str(references))
        parts.append(
            f"REFERENCES {schema}.{ref_table}({ref_column}) ON DELETE {on_delete}"
        )

    return " ".join(parts)


def build_create_table_sql_from_model(
    model: types.ModuleType,
    *,
    columns_attr: str | None = None,
    if_not_exists: bool = True,
    on_delete: str = "RESTRICT",
) -> str:
    """
    Собрать CREATE TABLE из модуля-модели (формат models/user.py).

    Ожидаются атрибуты модуля:
      - TABLE_NAME — имя таблицы;
      - SCHEMA — схема (по умолчанию public, если нет);
      - *_COLUMNS — словарь {имя_колонки: ColumnSpec}.

    Args:
        model: импортированный модуль, например ``import models.user as user_model``.
        columns_attr: имя словаря колонок, если в модуле их несколько.
        if_not_exists: добавить IF NOT EXISTS в DDL.
        on_delete: поведение ON DELETE для внешних ключей (references в ColumnSpec).

    Returns:
        Готовый SQL-текст CREATE TABLE.
    """
    table_name = getattr(model, "TABLE_NAME", None)
    if not table_name or not isinstance(table_name, str):
        raise ValueError(f"Model {model.__name__!r} must define TABLE_NAME: str.")

    schema = getattr(model, "SCHEMA", "public")
    if not isinstance(schema, str):
        raise ValueError(f"Model {model.__name__!r}: SCHEMA must be a string.")

    columns = _find_columns_dict(model, columns_attr)
    if not columns:
        raise ValueError(f"Model {model.__name__!r}: columns dict is empty.")

    column_lines = [
        _format_column_sql(name, spec, schema=schema, on_delete=on_delete)
        for name, spec in columns.items()
    ]
    exists_clause = "IF NOT EXISTS " if if_not_exists else ""
    body = ",\n    ".join(column_lines)
    return (
        f"CREATE TABLE {exists_clause}{schema}.{table_name} (\n"
        f"    {body}\n"
        f");"
    )


class PostgresDriver:
    """
    Универсальный драйвер PostgreSQL.

    Возможности:
    - управление жизненным циклом соединения (connect / close / commit / rollback);
    - использование как контекстный менеджер (with PostgresDriver() as db: ...);
    - универсальные CRUD-методы (insert, select, update, delete);
    - вспомогательные методы для работы со схемой (таблицы, колонки, DDL).

    Имена таблиц и колонок в CRUD передаются через psycopg2.sql.Identifier,
    что снижает риск SQL-инъекций при подстановке идентификаторов.
    Значения в WHERE и SET передаются через плейсхолдеры (%s).
    """

    def __init__(self, *, env_path: str = ".env") -> None:
        """
        Инициализация драйвера без открытия соединения.

        Args:
            env_path: путь к файлу .env с параметрами DB_HOST, DB_PORT и т.д.
                      Тот же подход, что в main.py: сначала загружаем .env.
        """
        # Подгружаем переменные окружения из файла (если файл есть)
        load_dotenv(env_path)

        # Словарь параметров для psycopg2.connect(); значения по умолчанию — для локальной разработки
        self.connection_params: dict[str, Any] = {
            "host": os.getenv("DB_HOST", "localhost"),
            "port": os.getenv("DB_PORT", "5432"),
            "dbname": os.getenv("DB_NAME", "test_db"),
            "user": os.getenv("DB_USER", "postgres"),
            "password": os.getenv("DB_PASSWORD", ""),
        }
        # Активное соединение; None — пока connect() не вызван или после close()
        self.connection: PgConnection | None = None

    # ----------------------------- API подключения ----------------------------- #

    def connect(self) -> None:
        """
        Открыть соединение с БД, если оно ещё не открыто.

        Повторный вызов безопасен: если соединение уже живое, ничего не делает.
        closed != 0 означает, что сокет закрыт (0 — открыто).
        """
        if self.connection is None or self.connection.closed != 0:
            self.connection = psycopg2.connect(**self.connection_params)
            self.connection.set_client_encoding("UTF-8")

    def close(self) -> None:
        """Закрыть активное соединение и освободить ресурсы на стороне клиента."""
        if self.connection is not None and self.connection.closed == 0:
            self.connection.close()

    def commit(self) -> None:
        """
        Зафиксировать текущую транзакцию (COMMIT).

        В psycopg2 по умолчанию autocommit выключен — изменения видны другим
        только после commit().
        """
        self._ensure_connection()
        self.connection.commit()

    def rollback(self) -> None:
        """Откатить текущую транзакцию (ROLLBACK) при ошибке или отмене операции."""
        self._ensure_connection()
        self.connection.rollback()

    def __enter__(self) -> "PostgresDriver":
        """
        Вход в контекстный менеджер: открываем соединение.

        Пример:
            with PostgresDriver() as db:
                row = db.fetch_one("SELECT 1 AS ok;")
        """
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        """
        Выход из контекста: commit при успехе, rollback при исключении, затем close.

        Returns:
            False — исключение не подавляется и пробрасывается дальше.
        """
        if self.connection is not None and self.connection.closed == 0:
            if exc is None:
                # Ошибок не было — сохраняем все изменения транзакции
                self.connection.commit()
            else:
                # Было исключение — откатываем незакоммиченные изменения
                self.connection.rollback()
            self.connection.close()
        return False

    # ------------------------------ Внутренние помощники ------------------------------ #

    def _ensure_connection(self) -> None:
        """
        Проверить, что соединение открыто; иначе RuntimeError.

        Вызывается перед любой операцией с БД, чтобы не получить
        неочевидную ошибку от psycopg2 на закрытом connection.
        """
        if self.connection is None or self.connection.closed != 0:
            raise RuntimeError("Database connection is not open. Call connect().")

    def execute(self, query: str, params: Sequence[Any] | None = None) -> None:
        """
        Выполнить запрос без возврата строк (INSERT/UPDATE/DELETE/DDL).

        Args:
            query: SQL-текст с плейсхолдерами %s при необходимости.
            params: кортеж/список значений для подстановки в %s.
        """
        self._ensure_connection()
        with self.connection.cursor() as cursor:
            cursor.execute(query, params)

    def fetch_one(
        self, query: str, params: Sequence[Any] | None = None
    ) -> dict[str, Any] | None:
        """
        Выполнить SELECT и вернуть одну строку как словарь {имя_колонки: значение}.

        Returns:
            Словарь с данными строки или None, если строк нет.
        """
        self._ensure_connection()
        with self.connection.cursor() as cursor:
            cursor.execute(query, params)
            row = cursor.fetchone()
            if row is None:
                return None
            # cursor.description — метаданные колонок; [0] — имя поля
            column_names = [desc[0] for desc in cursor.description]
            return dict(zip(column_names, row))

    def fetch_all(
        self, query: str, params: Sequence[Any] | None = None
    ) -> list[dict[str, Any]]:
        """
        Выполнить SELECT и вернуть все строки как список словарей.

        Удобно для произвольного SQL, когда не подходят методы select/insert.
        """
        self._ensure_connection()
        with self.connection.cursor() as cursor:
            cursor.execute(query, params)
            rows = cursor.fetchall()
            column_names = [desc[0] for desc in cursor.description]
            return [dict(zip(column_names, row)) for row in rows]

    # ---------------------------- Универсальный CRUD ---------------------------- #

    def insert(
        self, table: str, data: dict[str, Any], *, schema: str = "public"
    ) -> int:
        """
        Вставить одну строку в таблицу.

        Args:
            table: имя таблицы.
            data: словарь {колонка: значение}; ключи становятся списком колонок INSERT.
            schema: схема PostgreSQL (по умолчанию public).

        Returns:
            Значение колонки id из RETURNING id, либо 0, если RETURNING не вернул строку.

        Note:
            Предполагается наличие колонки id с SERIAL/IDENTITY.
            Имена таблицы и колонок экранируются через sql.Identifier.
        """
        self._ensure_connection()
        columns = list(data.keys())
        values = [data[column] for column in columns]

        # Собираем: INSERT INTO schema.table (col1, col2) VALUES (%s, %s) RETURNING id;
        query = sql.SQL(
            "INSERT INTO {}.{} ({}) VALUES ({}) RETURNING id;"
        ).format(
            sql.Identifier(schema),
            sql.Identifier(table),
            sql.SQL(", ").join(sql.Identifier(col) for col in columns),
            sql.SQL(", ").join(sql.Placeholder() for _ in columns),
        )

        with self.connection.cursor() as cursor:
            cursor.execute(query, values)
            row = cursor.fetchone()
            return int(row[0]) if row else 0

    def select(
        self,
        table: str,
        columns: Iterable[str] | None = None,
        where: dict[str, Any] | None = None,
        *,
        schema: str = "public",
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """
        Выбрать строки из таблицы с опциональными фильтрами.

        Args:
            table: имя таблицы.
            columns: список колонок для SELECT; None или не указано — все (*).
            where: условия равенства {колонка: значение}, объединяются через AND.
            schema: схема БД.
            limit: максимальное число строк (LIMIT); None — без ограничения.

        Returns:
            Список словарей — по одному на каждую строку результата.
        """
        self._ensure_connection()
        selected_columns = list(columns) if columns else ["*"]

        if selected_columns == ["*"]:
            select_part = sql.SQL("*")
        else:
            select_part = sql.SQL(", ").join(
                sql.Identifier(column) for column in selected_columns
            )

        base_query = sql.SQL("SELECT {} FROM {}.{}").format(
            select_part,
            sql.Identifier(schema),
            sql.Identifier(table),
        )

        params: list[Any] = []
        if where:
            # WHERE col1 = %s AND col2 = %s — значения только через плейсхолдеры
            where_columns = list(where.keys())
            where_parts = [
                sql.SQL("{} = {}").format(
                    sql.Identifier(column),
                    sql.Placeholder(),
                )
                for column in where_columns
            ]
            base_query = sql.SQL("{} WHERE {}").format(
                base_query,
                sql.SQL(" AND ").join(where_parts),
            )
            params.extend(where[column] for column in where_columns)

        if limit is not None:
            # LIMIT подставляем как литерал (целое число из кода), не из пользовательского ввода
            base_query = sql.SQL("{} LIMIT {}").format(
                base_query,
                sql.Literal(limit),
            )

        with self.connection.cursor() as cursor:
            cursor.execute(base_query, params)
            rows = cursor.fetchall()
            column_names = [desc[0] for desc in cursor.description]
            return [dict(zip(column_names, row)) for row in rows]

    def update(
        self,
        table: str,
        data: dict[str, Any],
        where: dict[str, Any],
        *,
        schema: str = "public",
    ) -> int:
        """
        Обновить строки, удовлетворяющие условию WHERE.

        Args:
            table: имя таблицы.
            data: новые значения {колонка: значение} для SET.
            where: условия отбора строк (обязательно, чтобы не обновить всю таблицу).
            schema: схема БД.

        Returns:
            Число затронутых строк (cursor.rowcount).

        Raises:
            ValueError: если data или where пустые.
        """
        self._ensure_connection()
        if not data:
            raise ValueError("`data` for update cannot be empty.")
        if not where:
            raise ValueError("`where` for update cannot be empty.")

        data_columns = list(data.keys())
        where_columns = list(where.keys())

        set_parts = [
            sql.SQL("{} = {}").format(
                sql.Identifier(column),
                sql.Placeholder(),
            )
            for column in data_columns
        ]
        where_parts = [
            sql.SQL("{} = {}").format(
                sql.Identifier(column),
                sql.Placeholder(),
            )
            for column in where_columns
        ]

        query = sql.SQL("UPDATE {}.{} SET {} WHERE {}").format(
            sql.Identifier(schema),
            sql.Identifier(table),
            sql.SQL(", ").join(set_parts),
            sql.SQL(" AND ").join(where_parts),
        )

        # Порядок параметров: сначала значения SET, затем значения WHERE
        params = [data[column] for column in data_columns] + [
            where[column] for column in where_columns
        ]

        with self.connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.rowcount

    def delete(
        self, table: str, where: dict[str, Any], *, schema: str = "public"
    ) -> int:
        """
        Удалить строки по условию WHERE.

        Args:
            table: имя таблицы.
            where: условия (обязательно — защита от DELETE без фильтра).
            schema: схема БД.

        Returns:
            Число удалённых строк.

        Raises:
            ValueError: если where пустой.
        """
        self._ensure_connection()
        if not where:
            raise ValueError("`where` for delete cannot be empty.")

        where_columns = list(where.keys())
        where_parts = [
            sql.SQL("{} = {}").format(
                sql.Identifier(column),
                sql.Placeholder(),
            )
            for column in where_columns
        ]

        query = sql.SQL("DELETE FROM {}.{} WHERE {}").format(
            sql.Identifier(schema),
            sql.Identifier(table),
            sql.SQL(" AND ").join(where_parts),
        )
        params = [where[column] for column in where_columns]

        with self.connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.rowcount

    # ------------------------------ Работа со схемой ------------------------------ #

    def table_exists(self, table: str, *, schema: str = "public") -> bool:
        """
        Проверить, существует ли таблица в указанной схеме.

        Использует системное представление information_schema.tables.
        """
        self._ensure_connection()
        query = """
            SELECT EXISTS (
                SELECT 1
                FROM information_schema.tables
                WHERE table_schema = %s
                  AND table_name = %s
            );
        """
        with self.connection.cursor() as cursor:
            cursor.execute(query, (schema, table))
            row = cursor.fetchone()
            return bool(row[0]) if row else False

    def list_tables(self, *, schema: str = "public") -> list[str]:
        """
        Получить отсортированный список имён таблиц в схеме.

        Не включает представления, если они не отображаются как BASE TABLE
        в information_schema для данной схемы (зависит от настроек БД).
        """
        self._ensure_connection()
        query = """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = %s
            ORDER BY table_name;
        """
        with self.connection.cursor() as cursor:
            cursor.execute(query, (schema,))
            return [row[0] for row in cursor.fetchall()]

    def get_table_columns(self, table: str, *, schema: str = "public") -> list[str]:
        """
        Список имён колонок таблицы в порядке ordinal_position.

        Удобно для отладки и динамической генерации запросов.
        """
        self._ensure_connection()
        query = """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = %s
              AND table_name = %s
            ORDER BY ordinal_position;
        """
        with self.connection.cursor() as cursor:
            cursor.execute(query, (schema, table))
            return [row[0] for row in cursor.fetchall()]

    def execute_create_table_ddl(self, create_sql: str) -> None:
        """
        Выполнить DDL (CREATE TABLE и т.п.) — не путать с create_table() для столов.

        Args:
            create_sql: полный текст, например CREATE TABLE ... (...);
        """
        self.execute(create_sql)

    def _check_table_exists(self, table: str, *, schema: str = "public") -> bool:
        """
        Внутренняя проверка: существует ли таблица в схеме.

        Обёртка над table_exists() для единообразия в create_table_from_model().
        """
        return self.table_exists(table, schema=schema)

    def create_table_from_model(
        self,
        model: type[Any] | types.ModuleType,
        *,
        table_name: str | None = None,
        schema: str | None = None,
        columns_attr: str | None = None,
        on_delete: str = "RESTRICT",
    ) -> bool:
        """
        Создать таблицу в PostgreSQL по Python-модели, если её ещё нет.

        Два режима работы
        -----------------
        1) **Класс dataclass** (рекомендуется): ``User``, ``Booking``, ``RestaurantTable``.
           Типы колонок берутся из аннотаций в конструкторе (@dataclass).
           Дополнительно подмешиваются USERS_COLUMNS из модуля, если они есть.

        2) **Модуль** ``models.user``: TABLE_NAME, SCHEMA, словарь *_COLUMNS
           (устаревший способ, сохранён для совместимости).

        Возможности
        -----------
        - проверка существования таблицы (_check_table_exists);
        - преобразование типов Python → PostgreSQL (_python_type_to_postgres);
        - Optional / ``T | None`` → nullable колонка;
        - поле ``id: int`` → SERIAL PRIMARY KEY;
        - ``user_id`` / ``table_id`` → INTEGER + FOREIGN KEY;
        - значения по умолчанию из dataclass и *_COLUMNS;
        - логирование шагов (модуль logging).

        Args:
            model: класс модели (User) или модуль (models.user).
            table_name: имя таблицы; иначе TABLE_NAME класса/модуля.
            schema: схема; иначе SCHEMA или ``public``.
            columns_attr: для модуля — имя словаря колонок (USERS_COLUMNS).
            on_delete: ON DELETE для внешних ключей.

        Returns:
            True — таблица создана; False — уже была, SQL не выполнялся.

        Example:
            from models.user import User
            from models.restaurant_tables import RestaurantTable
            from models.bookings import Booking

            with PostgresDriver() as db:
                db.create_table_from_model(User)
                db.create_table_from_model(RestaurantTable)
                db.create_table_from_model(Booking)
        """
        self._ensure_connection()

        resolved_table, resolved_schema = _resolve_model_table_metadata(
            model,
            table_name=table_name,
            schema=schema,
        )

        logger.info(
            "Проверка таблицы %s.%s для модели %r...",
            resolved_schema,
            resolved_table,
            model,
        )

        if self._check_table_exists(resolved_table, schema=resolved_schema):
            logger.info(
                "Таблица %s.%s уже существует — создание пропущено.",
                resolved_schema,
                resolved_table,
            )
            return False

        # Ветка 1: dataclass с аннотациями (User, Booking, …)
        if inspect.isclass(model) and dataclasses.is_dataclass(model):
            logger.info(
                "Создание таблицы %s.%s по dataclass %s (аннотации типов + inspect).",
                resolved_schema,
                resolved_table,
                model.__name__,
            )
            create_sql = _generate_create_table_sql(
                model,
                table_name=resolved_table,
                schema=resolved_schema,
                if_not_exists=True,
                on_delete=on_delete,
            )
        # Ветка 2: модуль models/*.py со словарём *_COLUMNS
        elif isinstance(model, types.ModuleType):
            logger.info(
                "Создание таблицы %s.%s по модулю %s (словарь *_COLUMNS).",
                resolved_schema,
                resolved_table,
                model.__name__,
            )
            create_sql = build_create_table_sql_from_model(
                model,
                columns_attr=columns_attr,
                if_not_exists=True,
                on_delete=on_delete,
            )
        else:
            raise TypeError(
                f"Неподдерживаемый тип model: {type(model)!r}. "
                "Передайте dataclass (User) или модуль (models.user)."
            )

        logger.debug("SQL CREATE TABLE:\n%s", create_sql)
        self.execute_create_table_ddl(create_sql)
        logger.info("Таблица %s.%s успешно создана.", resolved_schema, resolved_table)
        return True

    # -------------------- Доменный CRUD (Users / Столы / Брони) -------------------- #
    #
    # Ниже — методы «предметной области» поверх insert/select/update/delete.
    # Ключи в словаре data — реальные имена колонок PostgreSQL
    # (password_hash, seats_count, is_active, start_time, …).

    # --- Пользователи (таблица users) ---

    def create_user(self, data: dict[str, Any]) -> int:
        """
        CREATE: вставить пользователя.

        Ожидаемые ключи: email, password_hash, first_name, last_name,
        phone, role, is_active (без id, created_at, updated_at).
        """
        return self.insert(USERS_TABLE, data, schema=USERS_SCHEMA)

    def get_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        """READ ONE: одна строка users по первичному ключу id."""
        return self.fetch_one(
            f"SELECT * FROM {USERS_SCHEMA}.{USERS_TABLE} WHERE id = %s;",
            (user_id,),
        )

    def get_all_users(self) -> list[dict[str, Any]]:
        """READ ALL: все строки из users."""
        return self.select(USERS_TABLE, schema=USERS_SCHEMA)

    def update_user(self, user_id: int, data: dict[str, Any]) -> int:
        """
        UPDATE: изменить поля пользователя по id.

        Returns:
            Число обновлённых строк (0 — id не найден).
        """
        return self.update(
            USERS_TABLE, data, {"id": user_id}, schema=USERS_SCHEMA
        )

    def delete_user(self, user_id: int) -> int:
        """DELETE: удалить пользователя по id. Может вызвать ошибку FK при наличии броней."""
        return self.delete(USERS_TABLE, {"id": user_id}, schema=USERS_SCHEMA)

    # --- Столы ресторана (таблица restaurant_tables) ---

    def create_table(self, data: dict[str, Any]) -> int:
        """
        CREATE: добавить стол (запись в restaurant_tables, не DDL).

        Ключи: table_number, seats_count, label, zone, is_active, notes.
        """
        return self.insert(
            RESTAURANT_TABLES_TABLE, data, schema=RESTAURANT_TABLES_SCHEMA
        )

    def get_table_by_id(self, table_id: int) -> dict[str, Any] | None:
        """READ ONE: один стол по id."""
        return self.fetch_one(
            f"SELECT * FROM {RESTAURANT_TABLES_SCHEMA}.{RESTAURANT_TABLES_TABLE} "
            f"WHERE id = %s;",
            (table_id,),
        )

    def get_all_tables(self) -> list[dict[str, Any]]:
        """READ ALL: все столы."""
        return self.select(
            RESTAURANT_TABLES_TABLE, schema=RESTAURANT_TABLES_SCHEMA
        )

    def update_table(self, table_id: int, data: dict[str, Any]) -> int:
        """UPDATE: изменить стол по id (table_number, seats_count, zone, …)."""
        return self.update(
            RESTAURANT_TABLES_TABLE,
            data,
            {"id": table_id},
            schema=RESTAURANT_TABLES_SCHEMA,
        )

    def delete_table(self, table_id: int) -> int:
        """DELETE: удалить стол по id. Ошибка FK, если есть брони на этот стол."""
        return self.delete(
            RESTAURANT_TABLES_TABLE,
            {"id": table_id},
            schema=RESTAURANT_TABLES_SCHEMA,
        )

    # --- Бронирования (таблица bookings) ---

    def create_booking(self, data: dict[str, Any]) -> int:
        """
        CREATE: новая бронь.

        Ключи: user_id, table_id, start_time, end_time, guests_count, status.
        """
        return self.insert(BOOKINGS_TABLE, data, schema=BOOKINGS_SCHEMA)

    def get_booking_by_id(self, booking_id: int) -> dict[str, Any] | None:
        """READ ONE: одна бронь по id."""
        return self.fetch_one(
            f"SELECT * FROM {BOOKINGS_SCHEMA}.{BOOKINGS_TABLE} WHERE id = %s;",
            (booking_id,),
        )

    def get_all_bookings(self) -> list[dict[str, Any]]:
        """READ ALL: все бронирования."""
        return self.select(BOOKINGS_TABLE, schema=BOOKINGS_SCHEMA)

    def update_booking(self, booking_id: int, data: dict[str, Any]) -> int:
        """UPDATE: изменить бронь по id."""
        return self.update(
            BOOKINGS_TABLE,
            data,
            {"id": booking_id},
            schema=BOOKINGS_SCHEMA,
        )

    def delete_booking(self, booking_id: int) -> int:
        """DELETE: удалить бронь по id."""
        return self.delete(
            BOOKINGS_TABLE, {"id": booking_id}, schema=BOOKINGS_SCHEMA
        )

    def ensure_table_from_model(
        self,
        model: type[Any] | types.ModuleType,
        *,
        table_name: str | None = None,
        schema: str | None = None,
        columns_attr: str | None = None,
        on_delete: str = "RESTRICT",
    ) -> bool:
        """
        Псевдоним create_table_from_model() для обратной совместимости.

        См. create_table_from_model().
        """
        return self.create_table_from_model(
            model,
            table_name=table_name,
            schema=schema,
            columns_attr=columns_attr,
            on_delete=on_delete,
        )

    def drop_table(
        self, table: str, *, schema: str = "public", if_exists: bool = True
    ) -> None:
        """
        Удалить таблицу (DROP TABLE).

        Args:
            table: имя таблицы.
            schema: схема.
            if_exists: при True — DROP TABLE IF EXISTS (нет ошибки, если таблицы нет).
        """
        self._ensure_connection()
        query = sql.SQL("DROP TABLE {}{}.{};").format(
            sql.SQL("IF EXISTS ") if if_exists else sql.SQL(""),
            sql.Identifier(schema),
            sql.Identifier(table),
        )
        with self.connection.cursor() as cursor:
            cursor.execute(query)

    def truncate_table(
        self, table: str, *, schema: str = "public", restart_identity: bool = False
    ) -> None:
        """
        Очистить таблицу от всех строк (TRUNCATE).

        Быстрее DELETE без WHERE; не срабатывают триггеры ON DELETE по строкам.

        Args:
            table: имя таблицы.
            schema: схема.
            restart_identity: при True — сбросить счётчики SERIAL/IDENTITY (RESTART IDENTITY).
        """
        self._ensure_connection()
        if restart_identity:
            suffix = sql.SQL(" RESTART IDENTITY")
        else:
            suffix = sql.SQL("")

        query = sql.SQL("TRUNCATE TABLE {}.{}{};").format(
            sql.Identifier(schema),
            sql.Identifier(table),
            suffix,
        )
        with self.connection.cursor() as cursor:
            cursor.execute(query)


# Псевдоним класса из ТЗ (PostgreSQLDriver == PostgresDriver)
PostgreSQLDriver = PostgresDriver
