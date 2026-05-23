"""
Модель данных пользователя мини-системы бронирования.

Что здесь лежит
---------------
1. Описание колонок таблицы ``users`` (словарь USERS_COLUMNS) — по нему позже
   в backend соберёте SQL ``CREATE TABLE``.
2. Классы User / UserCreate / UserUpdate — как данные выглядят в Python-коде.
3. Блок RELATIONSHIPS — как пользователь связан с бронированиями и столиками
   через внешние ключи (FK). Сами FK в таблице users НЕ хранятся — об этом ниже.

Связи в базе (для начинающих)
-----------------------------
В PostgreSQL «связь» между сущностями обычно делают так:

  • У каждой таблицы есть первичный ключ (PRIMARY KEY) — чаще всего ``id``.
  • В «дочерней» таблице кладут колонку ``..._id`` с типом INTEGER и пишут
    FOREIGN KEY (...) REFERENCES родитель(id).

Пользователь (users) — «родитель» для бронирований. Столик (отдельная таблица)
— другой «родитель». Связь «кто забронировал какой столик» живёт в таблице
бронирований (bookings), а не в users:

    users.id  <-----  bookings.user_id
    restaurant_tables.id  <-----  bookings.table_id

То есть в ``users`` не будет колонки ``table_id``. Зато в ``bookings`` будут
``user_id`` и ``table_id``. Так проще: один пользователь — много броней,
один столик — много броней в разное время.

Когда будете создавать таблицы в backend, порядок такой:
  1) users
  2) restaurant_tables (столики)
  3) bookings (с FK на users и restaurant_tables)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypedDict


TABLE_NAME = "users"
SCHEMA = "public"
DEFAULT_ROLE = "client"  # client, admin, manager


# Имена связанных таблиц (заготовка под будущие модели в models/)
RESTAURANT_TABLES_TABLE = "restaurant_tables"
BOOKINGS_TABLE = "bookings"


class ColumnSpec(TypedDict, total=False):
    """Одна колонка: тип в PostgreSQL и ограничения."""

    pg_type: str
    nullable: bool
    unique: bool
    primary_key: bool
    default: str | None


class ForeignKeySpec(TypedDict):
    """
    Описание внешнего ключа, который будет в ДРУГОЙ таблице и ссылается на users.

    Пример: в bookings колонка user_id ссылается на users.id.
    Это не колонка users — только памятка для CREATE TABLE bookings.
    """

    child_table: str          # таблица, где лежит FK (например bookings)
    child_column: str         # колонка FK (например user_id)
    parent_table: str         # users
    parent_column: str        # обычно id
    on_delete: str            # RESTRICT | CASCADE | SET NULL ...
    description: str


USERS_COLUMNS: dict[str, ColumnSpec] = {
    "id": {
        "pg_type": "SERIAL",
        "nullable": False,
        "primary_key": True,
    },
    "email": {
        "pg_type": "VARCHAR(255)",
        "nullable": False,
        "unique": True,
    },
    "password_hash": {
        "pg_type": "VARCHAR(255)",
        "nullable": False,
    },
    "first_name": {
        "pg_type": "VARCHAR(100)",
        "nullable": False,
    },
    "last_name": {
        "pg_type": "VARCHAR(100)",
        "nullable": False,
    },
    "phone": {
        "pg_type": "VARCHAR(30)",
        "nullable": True,
    },
    "role": {
        "pg_type": "VARCHAR(20)",
        "nullable": False,
        "default": f"'{DEFAULT_ROLE}'",
    },
    "is_active": {
        "pg_type": "BOOLEAN",
        "nullable": False,
        "default": "TRUE",
    },
    "created_at": {
        "pg_type": "TIMESTAMPTZ",
        "nullable": False,
        "default": "NOW()",
    },
    "updated_at": {
        "pg_type": "TIMESTAMPTZ",
        "nullable": False,
        "default": "NOW()",
    },
}


# Кто ссылается на users.id (внешние ключи «на пользователя»)
FOREIGN_KEYS_TO_USERS: list[ForeignKeySpec] = [
    {
        "child_table": BOOKINGS_TABLE,
        "child_column": "user_id",
        "parent_table": TABLE_NAME,
        "parent_column": "id",
        "on_delete": "RESTRICT",
        "description": (
            "Бронирование всегда принадлежит одному пользователю. "
            "RESTRICT: нельзя удалить пользователя, пока есть его брони "
            "(сначала отменить/удалить брони)."
        ),
    },
]


# Цепочка до столиков (FK не в users, а в bookings — для полной картины схемы)
BOOKINGS_FOREIGN_KEYS_PLACEHOLDER: list[ForeignKeySpec] = [
    {
        "child_table": BOOKINGS_TABLE,
        "child_column": "table_id",
        "parent_table": RESTAURANT_TABLES_TABLE,
        "parent_column": "id",
        "on_delete": "RESTRICT",
        "description": (
            "Каждая бронь привязана к одному столику. "
            "Связь пользователь ↔ столик только через bookings."
        ),
    },
]


RELATIONSHIPS: dict[str, Any] = {
    "summary": "Пользователь связан со столиками только через таблицу бронирований.",
    "foreign_keys_to_this_table": FOREIGN_KEYS_TO_USERS,
    "booking_links_user_and_table": BOOKINGS_FOREIGN_KEYS_PLACEHOLDER,
}


def build_create_users_sql() -> str:
    """
    Пример DDL только для users (без FK — у users их нет).

    В backend можно вызывать этот текст или собирать SQL из USERS_COLUMNS вручную.
    """
    return f"""
CREATE TABLE IF NOT EXISTS {SCHEMA}.{TABLE_NAME} (
    id SERIAL PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    first_name VARCHAR(100) NOT NULL,
    last_name VARCHAR(100) NOT NULL,
    phone VARCHAR(30),
    role VARCHAR(20) NOT NULL DEFAULT '{DEFAULT_ROLE}',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
""".strip()


def build_create_bookings_sql() -> str:
    """
    Заготовка DDL для bookings — здесь как раз настраиваются FK на users и столики.

    Таблицу restaurant_tables вы создадите отдельной моделью; пока имя зафиксировано
    в константе RESTAURANT_TABLES_TABLE.
    """
    return f"""
CREATE TABLE IF NOT EXISTS {SCHEMA}.{BOOKINGS_TABLE} (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL
        REFERENCES {SCHEMA}.{TABLE_NAME}(id) ON DELETE RESTRICT,
    table_id INTEGER NOT NULL
        REFERENCES {SCHEMA}.{RESTAURANT_TABLES_TABLE}(id) ON DELETE RESTRICT,
    start_time TIMESTAMPTZ NOT NULL,
    end_time TIMESTAMPTZ NOT NULL,
    guests_count INTEGER NOT NULL DEFAULT 1,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
""".strip()


@dataclass
class User:
    """Пользователь, как одна строка в таблице users."""

    id: int
    email: str
    password_hash: str
    first_name: str
    last_name: str
    phone: str | None
    role: str
    is_active: bool
    created_at: datetime
    updated_at: datetime

    @property
    def full_name(self) -> str:
        """Удобное полное имя для отображения в UI (в БД хранятся имя и фамилия отдельно)."""
        return f"{self.first_name} {self.last_name}".strip()

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> User:
        """Собрать модель из dict, который вернул PostgresDriver.fetch_one / fetch_all."""
        return cls(
            id=row["id"],
            email=row["email"],
            password_hash=row["password_hash"],
            first_name=row["first_name"],
            last_name=row["last_name"],
            phone=row.get("phone"),
            role=row["role"],
            is_active=row["is_active"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@dataclass
class UserCreate:
    """Данные для регистрации: без id и без created_at / updated_at."""

    email: str
    password_hash: str
    first_name: str
    last_name: str
    phone: str | None = None
    role: str = DEFAULT_ROLE
    is_active: bool = True

    def to_insert_dict(self) -> dict[str, Any]:
        """Словарь для db.insert(TABLE_NAME, data)."""
        return {
            "email": self.email,
            "password_hash": self.password_hash,
            "first_name": self.first_name,
            "last_name": self.last_name,
            "phone": self.phone,
            "role": self.role,
            "is_active": self.is_active,
        }


@dataclass
class UserUpdate:
    """Частичное обновление: меняются только поля, которые вы передали (не None)."""

    email: str | None = None
    password_hash: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    phone: str | None = None
    role: str | None = None
    is_active: bool | None = None

    def to_update_dict(self) -> dict[str, Any]:
        """Словарь для db.update(TABLE_NAME, data=..., where=...)."""
        data: dict[str, Any] = {}
        if self.email is not None:
            data["email"] = self.email
        if self.password_hash is not None:
            data["password_hash"] = self.password_hash
        if self.first_name is not None:
            data["first_name"] = self.first_name
        if self.last_name is not None:
            data["last_name"] = self.last_name
        if self.phone is not None:
            data["phone"] = self.phone
        if self.role is not None:
            data["role"] = self.role
        if self.is_active is not None:
            data["is_active"] = self.is_active
        return data
