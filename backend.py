"""
Backend: проверка схемы БД, валидация и CRUD для users, restaurant_tables, bookings.

Слой backend вызывает доменные методы PostgresDriver (create_user, get_all_users, …),
преобразует строки БД в dataclass-модели и обрабатывает ошибки для GUI.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from functools import wraps
from typing import Any, Callable, TypeVar

import psycopg2
from psycopg2 import Error as Psycopg2Error
from psycopg2 import errors as pg_errors

from models.bookings import (
    TABLE_NAME as BOOKINGS_TABLE,
    SCHEMA as BOOKINGS_SCHEMA,
    Booking,
    BookingCreate,
    BookingStatus,
    BookingUpdate,
)
from models.restaurant_tables import (
    TABLE_NAME as RESTAURANT_TABLES_TABLE,
    SCHEMA as RESTAURANT_TABLES_SCHEMA,
    RestaurantTable,
    RestaurantTableCreate,
    RestaurantTableUpdate,
)
from models.user import (
    TABLE_NAME as USERS_TABLE,
    SCHEMA as USERS_SCHEMA,
    User,
    UserCreate,
    UserUpdate,
)
from postgres_driver import PostgresDriver

logger = logging.getLogger(__name__)

# Статусы, при которых бронь «держит» стол (пересечение по времени)
_ACTIVE_BOOKING_STATUSES = (
    BookingStatus.PENDING.value,
    BookingStatus.CONFIRMED.value,
)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

F = TypeVar("F", bound=Callable[..., Any])


class BackendError(Exception):
    """Базовая ошибка слоя backend."""


class RecordNotFoundError(BackendError):
    """Запись с указанным id не найдена."""


class TableNotAvailableError(BackendError):
    """Стол занят на выбранный интервал времени."""


class DeleteRestrictedError(BackendError):
    """Удаление запрещено: на запись ссылаются другие таблицы (например, bookings)."""


def _is_foreign_key_violation(exc: Psycopg2Error) -> bool:
    """Проверка: ошибка из-за внешнего ключа / RESTRICT при DELETE."""
    if isinstance(exc, (pg_errors.ForeignKeyViolation, pg_errors.RestrictViolation)):
        return True
    msg = str(exc).lower()
    return "foreign key" in msg or "restrict" in msg or "нарушает ограничение" in msg


def _friendly_delete_message(entity: str) -> str:
    """Текст для GUI при попытке удалить запись со связанными бронями."""
    if entity == "user":
        return (
            "Нельзя удалить пользователя: у него есть бронирования. "
            "Сначала удалите брони на вкладке «Бронирования» "
            "или деактивируйте пользователя (поле «Активен»)."
        )
    if entity == "table":
        return (
            "Нельзя удалить стол: на него есть бронирования. "
            "Сначала удалите или переназначите брони на вкладке «Бронирования»."
        )
    return "Нельзя удалить запись: на неё ссылаются бронирования."


def _log_db_errors(func: F) -> F:
    """Декоратор: логировать ошибки PostgreSQL и пробрасывать понятные BackendError."""

    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except Psycopg2Error as exc:
            if _is_foreign_key_violation(exc) and func.__name__.startswith("delete_"):
                entity = "booking"
                if "user" in func.__name__:
                    entity = "user"
                elif "table" in func.__name__:
                    entity = "table"
                raise DeleteRestrictedError(_friendly_delete_message(entity)) from exc
            logger.exception("Ошибка PostgreSQL в %s: %s", func.__name__, exc)
            raise BackendError(f"Ошибка базы данных: {exc}") from exc
        except BackendError:
            raise
        except Exception as exc:
            logger.exception("Неожиданная ошибка в %s: %s", func.__name__, exc)
            raise BackendError(str(exc)) from exc

    return wrapper  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Инициализация таблиц
# ---------------------------------------------------------------------------


def _ensure_bookings_time_columns(db: PostgresDriver) -> None:
    """
    Привести таблицу bookings к схеме со start_time / end_time.

    Если таблица создана по старой схеме (только booked_at), пересоздаём её.
    """
    if not db.table_exists(BOOKINGS_TABLE, schema=BOOKINGS_SCHEMA):
        return

    columns = set(db.get_table_columns(BOOKINGS_TABLE, schema=BOOKINGS_SCHEMA))
    if "start_time" in columns and "end_time" in columns:
        return

    logger.warning(
        "Таблица %s.%s без start_time/end_time — пересоздание (старая схема).",
        BOOKINGS_SCHEMA,
        BOOKINGS_TABLE,
    )
    db.drop_table(BOOKINGS_TABLE, schema=BOOKINGS_SCHEMA, if_exists=True)
    from models.bookings import Booking as BookingModel

    db.create_table_from_model(BookingModel)


_REQUIRED_TABLES: tuple[tuple[str, str], ...] = (
    (USERS_SCHEMA, USERS_TABLE),
    (RESTAURANT_TABLES_SCHEMA, RESTAURANT_TABLES_TABLE),
    (BOOKINGS_SCHEMA, BOOKINGS_TABLE),
)


def check_tables() -> None:
    """Проверить наличие таблиц. Не создаёт таблицы и не добавляет данные."""
    with PostgresDriver() as db:
        missing = [
            f"{schema}.{table}"
            for schema, table in _REQUIRED_TABLES
            if not db.table_exists(table, schema=schema)
        ]
    if missing:
        raise BackendError(
            "В базе отсутствуют таблицы: "
            + ", ".join(missing)
            + ". Создайте схему вручную: python backend.py"
        )
    logger.info("Проверка таблиц: все обязательные таблицы найдены.")


def create_tables() -> None:
    """Создать таблицы по dataclass-моделям (только для ручного запуска python backend.py)."""
    from models.bookings import Booking as BookingModel
    from models.restaurant_tables import RestaurantTable
    from models.user import User

    with PostgresDriver() as db:
        db.create_table_from_model(User)
        db.create_table_from_model(RestaurantTable)
        db.create_table_from_model(BookingModel)
        _ensure_bookings_time_columns(db)
    logger.info("Проверка/создание таблиц завершена.")


# ---------------------------------------------------------------------------
# Валидация перед записью в БД
# ---------------------------------------------------------------------------


def _validate_user_create(data: UserCreate) -> None:
    """Проверка полей нового пользователя до INSERT."""
    if not data.email.strip():
        raise ValueError("Укажите email.")
    if not _EMAIL_RE.match(data.email.strip()):
        raise ValueError("Некорректный формат email.")
    if not data.password_hash.strip():
        raise ValueError("Укажите пароль (хэш).")
    if not data.first_name.strip() or not data.last_name.strip():
        raise ValueError("Имя и фамилия обязательны.")


def _validate_user_update(data: UserUpdate) -> None:
    if data.email is not None and not _EMAIL_RE.match(data.email.strip()):
        raise ValueError("Некорректный формат email.")


def _validate_table_create(data: RestaurantTableCreate) -> None:
    if data.table_number <= 0:
        raise ValueError("Номер стола должен быть больше 0.")
    if data.seats_count <= 0:
        raise ValueError("Количество мест (seats_count) должно быть больше 0.")


def _validate_table_update(data: RestaurantTableUpdate) -> None:
    if data.table_number is not None and data.table_number <= 0:
        raise ValueError("Номер стола должен быть больше 0.")
    if data.seats_count is not None and data.seats_count <= 0:
        raise ValueError("Количество мест (seats_count) должно быть больше 0.")


def _validate_booking_create(db: PostgresDriver, data: BookingCreate) -> None:
    if data.guests_count <= 0:
        raise ValueError("Количество гостей должно быть больше 0.")
    if data.end_time <= data.start_time:
        raise ValueError("Время окончания должно быть позже начала.")
    if db.get_user_by_id(data.user_id) is None:
        raise ValueError(f"Пользователь с id={data.user_id} не найден.")
    if db.get_table_by_id(data.table_id) is None:
        raise ValueError(f"Стол с id={data.table_id} не найден.")


def _validate_booking_update(
    db: PostgresDriver,
    existing: Booking,
    data: BookingUpdate,
) -> None:
    if data.guests_count is not None and data.guests_count <= 0:
        raise ValueError("Количество гостей должно быть больше 0.")
    new_start = data.start_time if data.start_time is not None else existing.start_time
    new_end = data.end_time if data.end_time is not None else existing.end_time
    if new_end <= new_start:
        raise ValueError("Время окончания должно быть позже начала.")
    if data.user_id is not None and db.get_user_by_id(data.user_id) is None:
        raise ValueError(f"Пользователь с id={data.user_id} не найден.")
    if data.table_id is not None and db.get_table_by_id(data.table_id) is None:
        raise ValueError(f"Стол с id={data.table_id} не найден.")


# ---------------------------------------------------------------------------
# Users — CRUD
# ---------------------------------------------------------------------------


@_log_db_errors
def create_user(db: PostgresDriver, data: UserCreate) -> int:
    """CREATE: новый пользователь."""
    _validate_user_create(data)
    new_id = db.create_user(data.to_insert_dict())
    logger.info("Создан пользователь id=%s email=%s", new_id, data.email)
    return new_id


@_log_db_errors
def get_user_by_id(db: PostgresDriver, user_id: int) -> User | None:
    """READ ONE: пользователь по id."""
    row = db.get_user_by_id(user_id)
    return User.from_row(row) if row else None


# Псевдоним для совместимости со старым кодом
get_user = get_user_by_id


@_log_db_errors
def get_all_users(db: PostgresDriver) -> list[User]:
    """READ ALL: все пользователи."""
    rows = db.get_all_users()
    return [User.from_row(row) for row in rows]


list_users = get_all_users


@_log_db_errors
def update_user(db: PostgresDriver, user_id: int, data: UserUpdate) -> bool:
    """UPDATE: изменить пользователя по id."""
    _validate_user_update(data)
    payload = data.to_update_dict()
    if not payload:
        logger.warning("update_user: пустой набор полей для id=%s", user_id)
        return False
    affected = db.update_user(user_id, payload)
    if affected == 0:
        logger.warning("update_user: пользователь id=%s не найден", user_id)
        return False
    logger.info("Обновлён пользователь id=%s", user_id)
    return True


@_log_db_errors
def delete_user(db: PostgresDriver, user_id: int) -> bool:
    """DELETE: удалить пользователя (ошибка FK, если есть брони)."""
    affected = db.delete_user(user_id)
    if affected == 0:
        logger.warning("delete_user: пользователь id=%s не найден", user_id)
        return False
    logger.info("Удалён пользователь id=%s", user_id)
    return True


# ---------------------------------------------------------------------------
# Restaurant tables — CRUD
# ---------------------------------------------------------------------------


@_log_db_errors
def create_table(db: PostgresDriver, data: RestaurantTableCreate) -> int:
    """CREATE: новый стол в restaurant_tables."""
    _validate_table_create(data)
    new_id = db.create_table(data.to_insert_dict())
    logger.info("Создан стол id=%s номер=%s", new_id, data.table_number)
    return new_id


create_restaurant_table = create_table


@_log_db_errors
def get_table_by_id(db: PostgresDriver, table_id: int) -> RestaurantTable | None:
    """READ ONE: стол по id."""
    row = db.get_table_by_id(table_id)
    return RestaurantTable.from_row(row) if row else None


get_restaurant_table = get_table_by_id


@_log_db_errors
def get_all_tables(db: PostgresDriver) -> list[RestaurantTable]:
    """READ ALL: все столы."""
    rows = db.get_all_tables()
    return [RestaurantTable.from_row(row) for row in rows]


list_restaurant_tables = get_all_tables


@_log_db_errors
def update_table(
    db: PostgresDriver, table_id: int, data: RestaurantTableUpdate
) -> bool:
    """UPDATE: изменить стол по id."""
    _validate_table_update(data)
    payload = data.to_update_dict()
    if not payload:
        logger.warning("update_table: пустой набор полей для id=%s", table_id)
        return False
    affected = db.update_table(table_id, payload)
    if affected == 0:
        logger.warning("update_table: стол id=%s не найден", table_id)
        return False
    logger.info("Обновлён стол id=%s", table_id)
    return True


update_restaurant_table = update_table


@_log_db_errors
def delete_table(db: PostgresDriver, table_id: int) -> bool:
    """DELETE: удалить стол (ошибка FK, если есть брони на этот стол)."""
    affected = db.delete_table(table_id)
    if affected == 0:
        logger.warning("delete_table: стол id=%s не найден", table_id)
        return False
    logger.info("Удалён стол id=%s", table_id)
    return True


delete_restaurant_table = delete_table


# ---------------------------------------------------------------------------
# Bookings — доступность и CRUD
# ---------------------------------------------------------------------------


@_log_db_errors
def check_table_availability(
    db: PostgresDriver,
    table_id: int,
    start_time: datetime,
    end_time: datetime,
    *,
    exclude_booking_id: int | None = None,
) -> bool:
    """
    Проверить, свободен ли стол на интервал [start_time, end_time).

    Returns:
        True — стол свободен, False — есть пересечение с активной бронью.
    """
    if end_time <= start_time:
        logger.warning(
            "check_table_availability: end_time <= start_time для стола id=%s",
            table_id,
        )
        return False

    query = f"""
        SELECT EXISTS (
            SELECT 1
            FROM {BOOKINGS_SCHEMA}.{BOOKINGS_TABLE}
            WHERE table_id = %s
              AND status = ANY(%s)
              AND start_time < %s
              AND end_time > %s
    """
    params: list[Any] = [
        table_id,
        list(_ACTIVE_BOOKING_STATUSES),
        end_time,
        start_time,
    ]

    if exclude_booking_id is not None:
        query += " AND id <> %s"
        params.append(exclude_booking_id)

    query += ") AS has_overlap;"

    row = db.fetch_one(query, tuple(params))
    has_overlap = bool(row and row.get("has_overlap"))
    return not has_overlap


@_log_db_errors
def create_booking(db: PostgresDriver, data: BookingCreate) -> int:
    """
    CREATE: новая бронь, если стол свободен.

    Raises:
        TableNotAvailableError: стол занят на этот интервал.
    """
    _validate_booking_create(db, data)

    if not check_table_availability(
        db, data.table_id, data.start_time, data.end_time
    ):
        msg = (
            f"Стол id={data.table_id} занят с {data.start_time} по {data.end_time}."
        )
        logger.warning("create_booking отклонена: %s", msg)
        raise TableNotAvailableError(msg)

    new_id = db.create_booking(data.to_insert_dict())
    logger.info(
        "Создана бронь id=%s user_id=%s table_id=%s %s — %s",
        new_id,
        data.user_id,
        data.table_id,
        data.start_time,
        data.end_time,
    )
    return new_id


def create_booking_safe(db: PostgresDriver, data: BookingCreate) -> int | None:
    """CREATE без исключения при занятом столе — возвращает None."""
    try:
        return create_booking(db, data)
    except TableNotAvailableError:
        return None


@_log_db_errors
def get_booking_by_id(db: PostgresDriver, booking_id: int) -> Booking | None:
    """READ ONE: бронь по id."""
    row = db.get_booking_by_id(booking_id)
    return Booking.from_row(row) if row else None


get_booking = get_booking_by_id


@_log_db_errors
def get_all_bookings(db: PostgresDriver) -> list[Booking]:
    """READ ALL: все бронирования."""
    rows = db.get_all_bookings()
    return [Booking.from_row(row) for row in rows]


list_bookings = get_all_bookings


@_log_db_errors
def update_booking(
    db: PostgresDriver, booking_id: int, data: BookingUpdate
) -> bool:
    """UPDATE: изменить бронь; при смене стола/времени проверяется доступность."""
    existing = get_booking_by_id(db, booking_id)
    if existing is None:
        logger.warning("update_booking: бронь id=%s не найдена", booking_id)
        return False

    payload = data.to_update_dict()
    if not payload:
        logger.warning("update_booking: пустой набор полей для id=%s", booking_id)
        return False

    _validate_booking_update(db, existing, data)

    new_table_id = data.table_id if data.table_id is not None else existing.table_id
    new_start = data.start_time if data.start_time is not None else existing.start_time
    new_end = data.end_time if data.end_time is not None else existing.end_time

    if not check_table_availability(
        db,
        new_table_id,
        new_start,
        new_end,
        exclude_booking_id=booking_id,
    ):
        raise TableNotAvailableError(
            f"Стол id={new_table_id} занят с {new_start} по {new_end}."
        )

    affected = db.update_booking(booking_id, payload)
    logger.info("Обновлена бронь id=%s", booking_id)
    return affected > 0


@_log_db_errors
def delete_booking(db: PostgresDriver, booking_id: int) -> bool:
    """DELETE: удалить бронь по id."""
    affected = db.delete_booking(booking_id)
    if affected == 0:
        logger.warning("delete_booking: бронь id=%s не найдена", booking_id)
        return False
    logger.info("Удалена бронь id=%s", booking_id)
    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    create_tables()
