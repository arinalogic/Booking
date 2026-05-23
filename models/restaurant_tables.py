"""
Модель данных столика в ресторане (одна запись = один физический стол).

Что здесь лежит
---------------
1. RESTAURANT_TABLES_COLUMNS — описание колонок для CREATE TABLE.
2. Классы RestaurantTable / RestaurantTableCreate / RestaurantTableUpdate.
3. FOREIGN_KEYS_TO_RESTAURANT_TABLES — кто ссылается на этот стол (таблица bookings).

Связи (кратко)
--------------
В самой таблице restaurant_tables нет колонок user_id или booking_id.
Стол — справочник: «стол №5, 4 места, у окна».

Связь со столом в бронировании:

    restaurant_tables.id  <-----  bookings.table_id

Порядок создания таблиц в backend (как в user.py):
  1) users
  2) restaurant_tables   ← эта модель
  3) bookings (FK на users и restaurant_tables)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypedDict


TABLE_NAME = "restaurant_tables"
DEFAULT_ZONE = "main_hall"  # зона зала: main_hall, window, terrace, vip, bar
SCHEMA = "public"

# Связанные таблицы (имена совпадают с models/user.py)
USERS_TABLE = "users"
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
    Внешний ключ в другой таблице, который ссылается на restaurant_tables.id.

    В restaurant_tables таких колонок нет — только описание для DDL bookings.
    """

    child_table: str
    child_column: str
    parent_table: str
    parent_column: str
    on_delete: str
    description: str


RESTAURANT_TABLES_COLUMNS: dict[str, ColumnSpec] = {
    "id": {
        "pg_type": "SERIAL",
        "nullable": False,
        "primary_key": True,
    },
    "table_number": {
        "pg_type": "INTEGER",
        "nullable": False,
        "unique": True,
    },
    "label": {
        "pg_type": "VARCHAR(100)",
        "nullable": True,
    },
    "seats_count": {
        "pg_type": "INTEGER",
        "nullable": False,
    },
    "zone": {
        "pg_type": "VARCHAR(20)",
        "nullable": False,
        "default": f"'{DEFAULT_ZONE}'",
   
    },
    "is_active": {
        "pg_type": "BOOLEAN",
        "nullable": False,
        "default": "TRUE",
    },
    "notes": {
        "pg_type": "TEXT",
        "nullable": True,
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


FOREIGN_KEYS_TO_RESTAURANT_TABLES: list[ForeignKeySpec] = [
    {
        "child_table": BOOKINGS_TABLE,
        "child_column": "table_id",
        "parent_table": TABLE_NAME,
        "parent_column": "id",
        "on_delete": "RESTRICT",
        "description": (
            "Каждая бронь ссылается на один стол. "
            "RESTRICT: нельзя удалить стол, пока на него есть брони."
        ),
    },
]


RELATIONSHIPS: dict[str, Any] = {
    "summary": (
        "Стол связан с пользователями только через bookings: "
        "bookings.user_id → users, bookings.table_id → restaurant_tables."
    ),
    "foreign_keys_to_this_table": FOREIGN_KEYS_TO_RESTAURANT_TABLES,
}


def build_create_restaurant_tables_sql() -> str:
    """Пример DDL для таблицы столиков (без FK — стол никому не ссылается)."""
    return f"""
CREATE TABLE IF NOT EXISTS {SCHEMA}.{TABLE_NAME} (
    id SERIAL PRIMARY KEY,
    table_number INTEGER NOT NULL UNIQUE,
    label VARCHAR(100),
    seats_count INTEGER NOT NULL CHECK (seats_count > 0),
    zone VARCHAR(20) NOT NULL DEFAULT '{DEFAULT_ZONE}',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
""".strip()


@dataclass
class RestaurantTable:
    """Один стол в ресторане — одна строка в restaurant_tables."""

    id: int
    table_number: int
    label: str | None
    seats_count: int
    zone: str
    is_active: bool
    notes: str | None
    created_at: datetime
    updated_at: datetime

    @property
    def display_name(self) -> str:
        """Подпись для UI: «Стол 5» или «Стол 5 — VIP у окна»."""
        base = f"Стол {self.table_number}"
        if self.label:
            return f"{base} — {self.label}"
        return base

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> RestaurantTable:
        """Собрать модель из dict, который вернул PostgresDriver."""
        return cls(
            id=row["id"],
            table_number=row["table_number"],
            label=row.get("label"),
            seats_count=row["seats_count"],
            zone=row["zone"],
            is_active=row["is_active"],
            notes=row.get("notes"),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@dataclass
class RestaurantTableCreate:
    """Данные для добавления нового стола (без id и временных меток)."""

    table_number: int
    seats_count: int
    label: str | None = None
    zone: str = DEFAULT_ZONE
    is_active: bool = True
    notes: str | None = None

    def to_insert_dict(self) -> dict[str, Any]:
        """Словарь для db.insert(TABLE_NAME, data)."""
        return {
            "table_number": self.table_number,
            "label": self.label,
            "seats_count": self.seats_count,
            "zone": self.zone,
            "is_active": self.is_active,
            "notes": self.notes,
        }


@dataclass
class RestaurantTableUpdate:
    """Частичное обновление стола: только поля, которые передали (не None)."""

    table_number: int | None = None
    label: str | None = None
    seats_count: int | None = None
    zone: str | None = None
    is_active: bool | None = None
    notes: str | None = None

    def to_update_dict(self) -> dict[str, Any]:
        """Словарь для db.update(TABLE_NAME, data=..., where=...)."""
        data: dict[str, Any] = {}
        if self.table_number is not None:
            data["table_number"] = self.table_number
        if self.label is not None:
            data["label"] = self.label
        if self.seats_count is not None:
            data["seats_count"] = self.seats_count
        if self.zone is not None:
            data["zone"] = self.zone
        if self.is_active is not None:
            data["is_active"] = self.is_active
        if self.notes is not None:
            data["notes"] = self.notes
        return data
