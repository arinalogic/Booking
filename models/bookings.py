"""
Модель данных бронирования (одна запись = одна бронь столика).

Что здесь лежит
---------------
1. BOOKINGS_COLUMNS — колонки таблицы bookings, включая user_id и table_id.
2. Классы Booking / BookingCreate / BookingUpdate.
3. FOREIGN_KEYS_IN_BOOKINGS — внешние ключи, которые задаются именно в этой таблице.

Зачем отдельная таблица bookings
--------------------------------
Это «связующая» сущность между пользователем и столом:

    users.id  <-----  bookings.user_id
    restaurant_tables.id  <-----  bookings.table_id

Один пользователь может иметь много броней. Один стол — много броней в разное время.
В users и restaurant_tables колонок друг друга нет — только здесь.

Порядок CREATE TABLE в backend:
  1) users
  2) restaurant_tables
  3) bookings   ← эта модель (последней, т.к. ссылается на две другие)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, TypedDict


class BookingStatus(str, Enum):
    """Статус брони в жизненном цикле."""

    PENDING = "pending"          # создана, ждёт подтверждения
    CONFIRMED = "confirmed"      # подтверждена рестораном
    CANCELLED = "cancelled"      # отменена (гостем или персоналом)
    COMPLETED = "completed"      # гость пришёл, визит завершён
    NO_SHOW = "no_show"          # не явился


TABLE_NAME = "bookings"
SCHEMA = "public"

USERS_TABLE = "users"
RESTAURANT_TABLES_TABLE = "restaurant_tables"


class ColumnSpec(TypedDict, total=False):
    """Одна колонка: тип в PostgreSQL и ограничения."""

    pg_type: str
    nullable: bool
    unique: bool
    primary_key: bool
    default: str | None
    references: str | None  # для FK: "users(id)"


class ForeignKeySpec(TypedDict):
    """Внешний ключ, объявленный в колонках bookings."""

    column: str
    references_table: str
    references_column: str
    on_delete: str
    description: str


BOOKINGS_COLUMNS: dict[str, ColumnSpec] = {
    "id": {
        "pg_type": "SERIAL",
        "nullable": False,
        "primary_key": True,
    },
    "user_id": {
        "pg_type": "INTEGER",
        "nullable": False,
        "references": f"{USERS_TABLE}(id)",
    },
    "table_id": {
        "pg_type": "INTEGER",
        "nullable": False,
        "references": f"{RESTAURANT_TABLES_TABLE}(id)",
    },
    "start_time": {
        "pg_type": "TIMESTAMPTZ",
        "nullable": False,
    },
    "end_time": {
        "pg_type": "TIMESTAMPTZ",
        "nullable": False,
    },
    "guests_count": {
        "pg_type": "INTEGER",
        "nullable": False,
        "default": "1",
    },
    "status": {
        "pg_type": "VARCHAR(20)",
        "nullable": False,
        "default": f"'{BookingStatus.PENDING.value}'",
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


FOREIGN_KEYS_IN_BOOKINGS: list[ForeignKeySpec] = [
    {
        "column": "user_id",
        "references_table": USERS_TABLE,
        "references_column": "id",
        "on_delete": "RESTRICT",
        "description": "Кто забронировал. Нельзя удалить пользователя с активными бронями.",
    },
    {
        "column": "table_id",
        "references_table": RESTAURANT_TABLES_TABLE,
        "references_column": "id",
        "on_delete": "RESTRICT",
        "description": "Какой стол. Нельзя удалить стол, пока на него есть брони.",
    },
]


RELATIONSHIPS: dict[str, Any] = {
    "summary": "Бронь связывает одного пользователя и один стол на конкретное время.",
    "foreign_keys_in_this_table": FOREIGN_KEYS_IN_BOOKINGS,
    "links": {
        "user": f"{TABLE_NAME}.user_id → {USERS_TABLE}.id",
        "table": f"{TABLE_NAME}.table_id → {RESTAURANT_TABLES_TABLE}.id",
    },
}


def build_create_bookings_sql() -> str:
    """
    DDL для bookings — создавать после users и restaurant_tables.

    Здесь объявляются FOREIGN KEY на обе родительские таблицы.
    """
    return f"""
CREATE TABLE IF NOT EXISTS {SCHEMA}.{TABLE_NAME} (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL
        REFERENCES {SCHEMA}.{USERS_TABLE}(id) ON DELETE RESTRICT,
    table_id INTEGER NOT NULL
        REFERENCES {SCHEMA}.{RESTAURANT_TABLES_TABLE}(id) ON DELETE RESTRICT,
    start_time TIMESTAMPTZ NOT NULL,
    end_time TIMESTAMPTZ NOT NULL,
    guests_count INTEGER NOT NULL DEFAULT 1 CHECK (guests_count > 0),
    status VARCHAR(20) NOT NULL DEFAULT '{BookingStatus.PENDING.value}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
""".strip()


@dataclass
class Booking:
    """Одна бронь — одна строка в bookings."""

    id: int
    user_id: int
    table_id: int
    start_time: datetime
    end_time: datetime
    guests_count: int
    status: BookingStatus
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Booking:
        """Собрать модель из dict, который вернул PostgresDriver."""
        return cls(
            id=row["id"],
            user_id=row["user_id"],
            table_id=row["table_id"],
            start_time=row["start_time"],
            end_time=row["end_time"],
            guests_count=row["guests_count"],
            status=BookingStatus(row["status"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@dataclass
class BookingCreate:
    """Данные для новой брони (без id и временных меток записи)."""

    user_id: int
    table_id: int
    start_time: datetime
    end_time: datetime
    guests_count: int = 1
    status: BookingStatus = BookingStatus.PENDING

    def to_insert_dict(self) -> dict[str, Any]:
        """Словарь для db.insert(TABLE_NAME, data)."""
        return {
            "user_id": self.user_id,
            "table_id": self.table_id,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "guests_count": self.guests_count,
            "status": self.status.value,
        }


@dataclass
class BookingUpdate:
    """Частичное обновление брони: только переданные поля (не None)."""

    user_id: int | None = None
    table_id: int | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    guests_count: int | None = None
    status: BookingStatus | None = None

    def to_update_dict(self) -> dict[str, Any]:
        """Словарь для db.update(TABLE_NAME, data=..., where=...)."""
        data: dict[str, Any] = {}
        if self.user_id is not None:
            data["user_id"] = self.user_id
        if self.table_id is not None:
            data["table_id"] = self.table_id
        if self.start_time is not None:
            data["start_time"] = self.start_time
        if self.end_time is not None:
            data["end_time"] = self.end_time
        if self.guests_count is not None:
            data["guests_count"] = self.guests_count
        if self.status is not None:
            data["status"] = self.status.value
        return data
