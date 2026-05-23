"""
Графический интерфейс системы бронирования (tkinter / ttk).

Запуск: python gui.py
"""

from __future__ import annotations

import tkinter as tk
from datetime import date, datetime, timedelta
from tkinter import messagebox, ttk
from typing import Any, Callable

from backend import (
    BackendError,
    DeleteRestrictedError,
    TableNotAvailableError,
    check_table_availability,
    check_tables,
    create_booking,
    create_table,
    create_user,
    delete_booking,
    delete_table,
    delete_user,
    get_all_bookings,
    get_all_tables,
    get_all_users,
    update_booking,
    update_table,
    update_user,
)
from models.bookings import Booking, BookingCreate, BookingStatus, BookingUpdate
from models.restaurant_tables import (
    DEFAULT_ZONE,
    RestaurantTable,
    RestaurantTableCreate,
    RestaurantTableUpdate,
)
from models.user import DEFAULT_ROLE, User, UserCreate, UserUpdate
from postgres_driver import PostgresDriver

# --- Константы UI ---

DATE_FMT = "%Y-%m-%d"
TIME_FMT = "%H:%M"
DATE_HINT = "ГГГГ-ММ-ДД"
TIME_HINT = "ЧЧ:ММ"

DATETIME_FMT = f"{DATE_FMT} {TIME_FMT}"
DATETIME_HINT = f"{DATE_HINT} {TIME_HINT}"

USER_ROLES = ("client", "admin", "manager")
TABLE_ZONES = ("main_hall", "window", "terrace", "vip", "bar")
BOOKING_STATUSES = tuple(s.value for s in BookingStatus)
BOOL_CHOICES = ("Да", "Нет")


def _parse_datetime(value: str) -> datetime:
    value = value.strip()
    for fmt in (DATETIME_FMT, "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise ValueError(f"Неверный формат даты. Используйте: {DATETIME_HINT}")


def _format_dt(dt: datetime) -> str:
    return dt.strftime(DATETIME_FMT)


def _format_date(dt: datetime) -> str:
    return dt.strftime(DATE_FMT)


def _format_time(dt: datetime) -> str:
    return dt.strftime(TIME_FMT)


def _parse_date(value: str) -> date:
    value = value.strip()
    try:
        return datetime.strptime(value, DATE_FMT).date()
    except ValueError as exc:
        raise ValueError(f"Неверный формат даты. Используйте: {DATE_HINT}") from exc


def _parse_time(value: str) -> tuple[int, int]:
    value = value.strip()
    for fmt in (TIME_FMT, "%H:%M:%S"):
        try:
            parsed = datetime.strptime(value, fmt)
            return parsed.hour, parsed.minute
        except ValueError:
            continue
    raise ValueError(f"Неверный формат времени. Используйте: {TIME_HINT}")


def _combine_date_time(day: date, time_str: str) -> datetime:
    hour, minute = _parse_time(time_str)
    return datetime(day.year, day.month, day.day, hour, minute)


def _user_display(user: User) -> str:
    name = f"{user.first_name} {user.last_name}".strip()
    return name or user.email


def _table_display(table: RestaurantTable) -> str:
    return f"№ {table.table_number}"


def _bool_to_ru(value: bool) -> str:
    return "Да" if value else "Нет"


def _ru_to_bool(value: str) -> bool:
    return value.strip().lower() in ("да", "yes", "true", "1")


def _show_backend_error(exc: Exception) -> None:
    messagebox.showerror("Ошибка", str(exc))


def _is_fk_restrict_violation(exc: BackendError) -> bool:
    """Ошибка PostgreSQL RESTRICT при удалении записи со связанными бронями."""
    msg = str(exc).lower()
    markers = (
        "restrict",
        "foreign key",
        "нарушает ограничение",
        "bookings_user_id_fkey",
        "bookings_table_id_fkey",
        "есть ссылки в таблице",
    )
    return any(marker in msg for marker in markers)


def _show_delete_error(exc: BackendError, entity_name: str) -> None:
    # DeleteRestrictedError — понятное сообщение из backend (FK / RESTRICT)
    if isinstance(exc, DeleteRestrictedError):
        messagebox.showwarning("Удаление невозможно", str(exc))
        return

    if not _is_fk_restrict_violation(exc):
        _show_backend_error(exc)
        return

    name = entity_name.lower()
    if "пользователь" in name:
        text = (
            "Нельзя удалить пользователя: у него есть бронирования.\n\n"
            "Сначала удалите брони на вкладке «Бронирования» "
            "или деактивируйте пользователя (поле «Активен»)."
        )
    elif "стол" in name:
        text = (
            "Нельзя удалить стол: на него есть бронирования.\n\n"
            "Сначала удалите или переназначите брони на вкладке «Бронирования»."
        )
    else:
        text = "Нельзя удалить запись: на неё ссылаются бронирования."

    messagebox.showwarning("Удаление невозможно", text)


# ---------------------------------------------------------------------------
# Модальное окно формы
# ---------------------------------------------------------------------------


class FormDialog(tk.Toplevel):
    """Базовое модальное окно с полями ввода."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        fields: list[dict[str, Any]],
        on_save: Callable[[dict[str, str]], bool],
    ) -> None:
        super().__init__(parent)
        self.title(title)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.grab_set()

        self._vars: dict[str, tk.StringVar] = {}
        self._on_save = on_save

        body = ttk.Frame(self, padding=12)
        body.grid(row=0, column=0, sticky="nsew")

        for row, spec in enumerate(fields):
            label = ttk.Label(body, text=spec["label"])
            label.grid(row=row, column=0, sticky="w", pady=4, padx=(0, 8))

            var = tk.StringVar(value=spec.get("value", ""))
            self._vars[spec["name"]] = var

            if spec.get("widget") == "combobox":
                widget = ttk.Combobox(
                    body,
                    textvariable=var,
                    values=spec.get("values", []),
                    state="readonly",
                    width=36,
                )
            else:
                widget = ttk.Entry(body, textvariable=var, width=38)
                if spec.get("show"):
                    widget.configure(show=spec["show"])

            widget.grid(row=row, column=1, sticky="ew", pady=4)

        body.columnconfigure(1, weight=1)

        btn_frame = ttk.Frame(self, padding=(12, 0, 12, 12))
        btn_frame.grid(row=1, column=0, sticky="e")

        ttk.Button(btn_frame, text="Сохранить", command=self._save).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(btn_frame, text="Отмена", command=self.destroy).pack(side="left")

        self.bind("<Return>", lambda _e: self._save())
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        self.update_idletasks()
        self._center_over_parent(parent)

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        pw = parent.winfo_toplevel()
        x = pw.winfo_rootx() + (pw.winfo_width() - self.winfo_width()) // 2
        y = pw.winfo_rooty() + (pw.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def _save(self) -> None:
        data = {name: var.get() for name, var in self._vars.items()}
        try:
            if self._on_save(data):
                self.destroy()
        except (ValueError, BackendError) as exc:
            _show_backend_error(exc)
        except TableNotAvailableError:
            messagebox.showerror(
                "Ошибка", "Этот стол уже занят на выбранное время!"
            )

    def get_values(self) -> dict[str, str]:
        return {name: var.get() for name, var in self._vars.items()}


# ---------------------------------------------------------------------------
# Базовая вкладка CRUD
# ---------------------------------------------------------------------------


class CrudTab(ttk.Frame):
    """
    Базовая вкладка CRUD: Treeview + кнопки Добавить / Редактировать / Удалить.

    Наследники реализуют load_records и on_add/on_edit/on_delete — вызовы backend.
    """

    def __init__(self, parent: ttk.Notebook, app: BookingApp) -> None:
        super().__init__(parent, padding=8)
        self.app = app
        self._records: list[Any] = []
        self._selected_id: int | None = None

        self._build_layout()
        self._bind_events()

    # --- Абстрактные хуки (переопределяются в наследниках) ---

    @property
    def entity_name(self) -> str:
        raise NotImplementedError

    @property
    def columns(self) -> tuple[str, ...]:
        raise NotImplementedError

    @property
    def headings(self) -> dict[str, str]:
        raise NotImplementedError

    def load_records(self, db: PostgresDriver) -> list[Any]:
        raise NotImplementedError

    def row_values(self, record: Any) -> tuple[Any, ...]:
        raise NotImplementedError

    def format_details(self, record: Any) -> str:
        raise NotImplementedError

    def get_record_id(self, record: Any) -> int:
        return record.id

    def on_add(self, db: PostgresDriver, data: dict[str, str]) -> bool:
        raise NotImplementedError

    def on_edit(self, db: PostgresDriver, record_id: int, data: dict[str, str]) -> bool:
        raise NotImplementedError

    def on_delete(self, db: PostgresDriver, record_id: int) -> bool:
        raise NotImplementedError

    def form_fields_add(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def form_fields_edit(self, record: Any) -> list[dict[str, Any]]:
        raise NotImplementedError

    def _build_control_panel_extras(self, _right: ttk.Frame) -> None:
        """Дополнительные элементы правой панели (переопределяется во вкладках)."""
        return

    # --- UI ---

    def _build_layout(self) -> None:
        paned = ttk.Panedwindow(self, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True)

        left = ttk.Frame(paned)
        paned.add(left, weight=3)

        tree_frame = ttk.Frame(left)
        tree_frame.pack(fill=tk.BOTH, expand=True)

        self.tree = ttk.Treeview(
            tree_frame,
            columns=self.columns,
            show="headings",
            selectmode="browse",
        )
        for col in self.columns:
            self.tree.heading(col, text=self.headings.get(col, col))
            width = 130 if col in ("user_name", "email") else 100
            self.tree.column(col, width=width, anchor=tk.W)

        scroll = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        right = ttk.Frame(paned, padding=(12, 0, 0, 0))
        paned.add(right, weight=1)

        ttk.Label(right, text="Действия", font=("", 10, "bold")).pack(anchor=tk.W, pady=(0, 8))

        ttk.Button(right, text="Добавить", command=self._open_add).pack(fill=tk.X, pady=2)
        ttk.Button(right, text="Редактировать", command=self._open_edit).pack(
            fill=tk.X, pady=2
        )
        ttk.Button(right, text="Удалить", command=self._delete).pack(fill=tk.X, pady=2)
        ttk.Button(right, text="Обновить список", command=self.refresh).pack(
            fill=tk.X, pady=2
        )

        self._build_control_panel_extras(right)

        ttk.Separator(right, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=12)

        ttk.Label(right, text="Информация / Детали", font=("", 10, "bold")).pack(
            anchor=tk.W, pady=(0, 4)
        )

        details_frame = ttk.Frame(right)
        details_frame.pack(fill=tk.BOTH, expand=True)

        self.details = tk.Text(
            details_frame,
            wrap=tk.WORD,
            height=16,
            width=32,
            state=tk.DISABLED,
            font=("Segoe UI", 9),
            relief=tk.FLAT,
            borderwidth=1,
        )
        details_scroll = ttk.Scrollbar(
            details_frame, orient=tk.VERTICAL, command=self.details.yview
        )
        self.details.configure(yscrollcommand=details_scroll.set)
        self.details.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        details_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    def _bind_events(self) -> None:
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

    def _on_select(self, _event: tk.Event | None = None) -> None:
        sel = self.tree.selection()
        if not sel:
            self._selected_id = None
            self._set_details("")
            return

        item = self.tree.item(sel[0])
        record_id = int(item["values"][0])
        self._selected_id = record_id
        record = self._find_record(record_id)
        if record:
            self._set_details(self.format_details(record))

    def _find_record(self, record_id: int) -> Any | None:
        for rec in self._records:
            if self.get_record_id(rec) == record_id:
                return rec
        return None

    def _set_details(self, text: str) -> None:
        self.details.configure(state=tk.NORMAL)
        self.details.delete("1.0", tk.END)
        self.details.insert("1.0", text)
        self.details.configure(state=tk.DISABLED)

    def refresh(self) -> None:
        try:
            with PostgresDriver() as db:
                self._records = self.load_records(db)
        except BackendError as exc:
            _show_backend_error(exc)
            return

        self.tree.delete(*self.tree.get_children())
        for rec in self._records:
            self.tree.insert("", tk.END, values=self.row_values(rec))

        self._selected_id = None
        self._set_details("")

    def _get_selected_record(self) -> Any | None:
        if self._selected_id is None:
            messagebox.showwarning("Внимание", "Выберите запись в таблице.")
            return None
        return self._find_record(self._selected_id)

    def _open_add(self) -> None:
        FormDialog(
            self,
            f"Добавить — {self.entity_name}",
            self.form_fields_add(),
            on_save=lambda data: self._save_add(data),
        )

    def _save_add(self, data: dict[str, str]) -> bool:
        with PostgresDriver() as db:
            return self.on_add(db, data)

    def _open_edit(self) -> None:
        record = self._get_selected_record()
        if record is None:
            return
        FormDialog(
            self,
            f"Редактировать — {self.entity_name}",
            self.form_fields_edit(record),
            on_save=lambda data: self._save_edit(self.get_record_id(record), data),
        )

    def _save_edit(self, record_id: int, data: dict[str, str]) -> bool:
        with PostgresDriver() as db:
            return self.on_edit(db, record_id, data)

    def _delete(self) -> None:
        record = self._get_selected_record()
        if record is None:
            return
        record_id = self.get_record_id(record)
        if not messagebox.askyesno(
            "Подтверждение",
            f"Удалить {self.entity_name.lower()} (id={record_id})?",
        ):
            return
        try:
            with PostgresDriver() as db:
                ok = self.on_delete(db, record_id)
        except BackendError as exc:
            _show_delete_error(exc, self.entity_name)
            return

        if ok:
            self.refresh()
        else:
            messagebox.showwarning(
                "Внимание", f"Запись id={record_id} не найдена или не удалена."
            )


# ---------------------------------------------------------------------------
# Вкладка «Пользователи»
# ---------------------------------------------------------------------------


class UsersTab(CrudTab):
    @property
    def entity_name(self) -> str:
        return "Пользователь"

    @property
    def columns(self) -> tuple[str, ...]:
        return ("id", "email", "first_name", "last_name", "role", "is_active")

    @property
    def headings(self) -> dict[str, str]:
        return {
            "id": "ID",
            "email": "Email",
            "first_name": "Имя",
            "last_name": "Фамилия",
            "role": "Роль",
            "is_active": "Активен",
        }

    def load_records(self, db: PostgresDriver) -> list[User]:
        # READ ALL через backend → PostgresDriver.get_all_users()
        return get_all_users(db)

    def row_values(self, record: User) -> tuple[Any, ...]:
        return (
            record.id,
            record.email,
            record.first_name,
            record.last_name,
            record.role,
            _bool_to_ru(record.is_active),
        )

    def format_details(self, record: User) -> str:
        phone = record.phone or "—"
        return (
            f"ID: {record.id}\n"
            f"Email: {record.email}\n"
            f"Имя: {record.first_name}\n"
            f"Фамилия: {record.last_name}\n"
            f"Телефон: {phone}\n"
            f"Роль: {record.role}\n"
            f"Активен: {_bool_to_ru(record.is_active)}\n"
            f"Создан: {record.created_at}\n"
            f"Обновлён: {record.updated_at}"
        )

    def _user_form_fields(self, record: User | None = None) -> list[dict[str, Any]]:
        return [
            {
                "name": "email",
                "label": "Email:",
                "value": "" if record is None else record.email,
            },
            {
                "name": "password_hash",
                "label": "Пароль (хэш):",
                "value": "" if record is None else record.password_hash,
                "show": "*",
            },
            {
                "name": "first_name",
                "label": "Имя:",
                "value": "" if record is None else record.first_name,
            },
            {
                "name": "last_name",
                "label": "Фамилия:",
                "value": "" if record is None else record.last_name,
            },
            {
                "name": "phone",
                "label": "Телефон:",
                "value": "" if record is None else (record.phone or ""),
            },
            {
                "name": "role",
                "label": "Роль:",
                "value": DEFAULT_ROLE if record is None else record.role,
                "widget": "combobox",
                "values": USER_ROLES,
            },
            {
                "name": "is_active",
                "label": "Активен:",
                "value": "Да" if record is None else _bool_to_ru(record.is_active),
                "widget": "combobox",
                "values": BOOL_CHOICES,
            },
        ]

    def form_fields_add(self) -> list[dict[str, Any]]:
        return self._user_form_fields()

    def form_fields_edit(self, record: User) -> list[dict[str, Any]]:
        return self._user_form_fields(record)

    def on_add(self, db: PostgresDriver, data: dict[str, str]) -> bool:
        if not data["password_hash"].strip():
            raise ValueError("Укажите пароль (хэш).")
        payload = UserCreate(
            email=data["email"].strip(),
            password_hash=data["password_hash"].strip(),
            first_name=data["first_name"].strip(),
            last_name=data["last_name"].strip(),
            phone=data["phone"].strip() or None,
            role=data["role"],
            is_active=_ru_to_bool(data["is_active"]),
        )
        create_user(db, payload)
        self.refresh()
        return True

    def on_edit(self, db: PostgresDriver, record_id: int, data: dict[str, str]) -> bool:
        payload = UserUpdate(
            email=data["email"].strip(),
            password_hash=data["password_hash"].strip() or None,
            first_name=data["first_name"].strip(),
            last_name=data["last_name"].strip(),
            phone=data["phone"].strip() or None,
            role=data["role"],
            is_active=_ru_to_bool(data["is_active"]),
        )
        if not update_user(db, record_id, payload):
            messagebox.showwarning("Внимание", "Не удалось обновить пользователя.")
            return False
        self.refresh()
        return True

    def on_delete(self, db: PostgresDriver, record_id: int) -> bool:
        return delete_user(db, record_id)


# ---------------------------------------------------------------------------
# Вкладка «Столы»
# ---------------------------------------------------------------------------


class TablesTab(CrudTab):
    @property
    def entity_name(self) -> str:
        return "Стол"

    @property
    def columns(self) -> tuple[str, ...]:
        return ("id", "table_number", "seats_count", "zone", "is_active")

    @property
    def headings(self) -> dict[str, str]:
        return {
            "id": "ID",
            "table_number": "№ стола",
            "seats_count": "Мест",
            "zone": "Зона",
            "is_active": "Активен",
        }

    def load_records(self, db: PostgresDriver) -> list[RestaurantTable]:
        return get_all_tables(db)

    def row_values(self, record: RestaurantTable) -> tuple[Any, ...]:
        return (
            record.id,
            record.table_number,
            record.seats_count,
            record.zone,
            _bool_to_ru(record.is_active),
        )

    def format_details(self, record: RestaurantTable) -> str:
        return (
            f"ID: {record.id}\n"
            f"№ стола: {record.table_number}\n"
            f"Подпись: {record.label or '—'}\n"
            f"Мест: {record.seats_count}\n"
            f"Зона: {record.zone}\n"
            f"Активен: {_bool_to_ru(record.is_active)}\n"
            f"Заметки: {record.notes or '—'}\n"
            f"Создан: {record.created_at}\n"
            f"Обновлён: {record.updated_at}"
        )

    def _table_form_fields(
        self, record: RestaurantTable | None = None
    ) -> list[dict[str, Any]]:
        return [
            {
                "name": "table_number",
                "label": "№ стола:",
                "value": "" if record is None else str(record.table_number),
            },
            {
                "name": "label",
                "label": "Подпись:",
                "value": "" if record is None else (record.label or ""),
            },
            {
                "name": "seats_count",
                "label": "Кол-во мест:",
                "value": "" if record is None else str(record.seats_count),
            },
            {
                "name": "zone",
                "label": "Зона:",
                "value": DEFAULT_ZONE if record is None else record.zone,
                "widget": "combobox",
                "values": TABLE_ZONES,
            },
            {
                "name": "is_active",
                "label": "Активен:",
                "value": "Да" if record is None else _bool_to_ru(record.is_active),
                "widget": "combobox",
                "values": BOOL_CHOICES,
            },
            {
                "name": "notes",
                "label": "Заметки:",
                "value": "" if record is None else (record.notes or ""),
            },
        ]

    def form_fields_add(self) -> list[dict[str, Any]]:
        return self._table_form_fields()

    def form_fields_edit(self, record: RestaurantTable) -> list[dict[str, Any]]:
        return self._table_form_fields(record)

    def on_add(self, db: PostgresDriver, data: dict[str, str]) -> bool:
        payload = RestaurantTableCreate(
            table_number=int(data["table_number"]),
            label=data["label"].strip() or None,
            seats_count=int(data["seats_count"]),
            zone=data["zone"],
            is_active=_ru_to_bool(data["is_active"]),
            notes=data["notes"].strip() or None,
        )
        create_table(db, payload)
        self.refresh()
        return True

    def on_edit(
        self, db: PostgresDriver, record_id: int, data: dict[str, str]
    ) -> bool:
        payload = RestaurantTableUpdate(
            table_number=int(data["table_number"]),
            label=data["label"].strip() or None,
            seats_count=int(data["seats_count"]),
            zone=data["zone"],
            is_active=_ru_to_bool(data["is_active"]),
            notes=data["notes"].strip() or None,
        )
        if not update_table(db, record_id, payload):
            messagebox.showwarning("Внимание", "Не удалось обновить стол.")
            return False
        self.refresh()
        return True

    def on_delete(self, db: PostgresDriver, record_id: int) -> bool:
        return delete_table(db, record_id)


# ---------------------------------------------------------------------------
# Форма бронирования (модальное окно)
# ---------------------------------------------------------------------------


class BookingFormDialog(tk.Toplevel):
    """Модальная форма добавления/редактирования брони с выбором из справочников."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        record: Booking | None,
        on_save: Callable[[dict[str, str]], bool],
    ) -> None:
        super().__init__(parent)
        self.title(title)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.grab_set()

        self._record = record
        self._on_save = on_save
        self._user_id_by_label: dict[str, int] = {}
        self._table_id_by_label: dict[str, int] = {}

        self._load_lookups()

        body = ttk.Frame(self, padding=12)
        body.grid(row=0, column=0, sticky="nsew")

        self._user_var = tk.StringVar()
        self._table_var = tk.StringVar()
        self._date_var = tk.StringVar()
        self._start_var = tk.StringVar()
        self._end_var = tk.StringVar()
        self._guests_var = tk.StringVar(value="1")
        self._status_var = tk.StringVar(value=BookingStatus.PENDING.value)

        if record is not None:
            for label, uid in self._user_id_by_label.items():
                if uid == record.user_id:
                    self._user_var.set(label)
                    break
            for label, tid in self._table_id_by_label.items():
                if tid == record.table_id:
                    self._table_var.set(label)
                    break
            self._date_var.set(_format_date(record.start_time))
            self._start_var.set(_format_time(record.start_time))
            self._end_var.set(_format_time(record.end_time))
            self._guests_var.set(str(record.guests_count))
            status = (
                record.status.value
                if isinstance(record.status, BookingStatus)
                else str(record.status)
            )
            self._status_var.set(status)
        else:
            self._date_var.set(date.today().strftime(DATE_FMT))

        fields: list[tuple[str, tk.Variable, str, list[str] | None]] = [
            ("Пользователь:", self._user_var, "combobox", self._user_labels),
            ("Стол:", self._table_var, "combobox", self._table_labels),
            ("Дата:", self._date_var, "combobox", self._date_choices),
            (f"Время начала ({TIME_HINT}):", self._start_var, "time", None),
            (f"Время окончания ({TIME_HINT}):", self._end_var, "time", None),
            ("Кол-во гостей:", self._guests_var, "entry", None),
            ("Статус:", self._status_var, "combobox", list(BOOKING_STATUSES)),
        ]

        for row, (label_text, var, kind, values) in enumerate(fields):
            ttk.Label(body, text=label_text).grid(
                row=row, column=0, sticky="w", pady=4, padx=(0, 8)
            )
            if kind == "combobox":
                combo_state = "normal" if label_text.startswith("Дата") else "readonly"
                widget = ttk.Combobox(
                    body,
                    textvariable=var,
                    values=values or [],
                    state=combo_state,
                    width=36,
                )
            else:
                widget = ttk.Entry(body, textvariable=var, width=38)
            widget.grid(row=row, column=1, sticky="ew", pady=4)

        body.columnconfigure(1, weight=1)

        btn_frame = ttk.Frame(self, padding=(12, 0, 12, 12))
        btn_frame.grid(row=1, column=0, sticky="e")
        ttk.Button(btn_frame, text="Сохранить", command=self._save).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(btn_frame, text="Отмена", command=self.destroy).pack(side="left")

        self.bind("<Return>", lambda _e: self._save())
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.update_idletasks()
        self._center_over_parent(parent)

    def _load_lookups(self) -> None:
        with PostgresDriver() as db:
            users = get_all_users(db)
            tables = get_all_tables(db)

        self._users = {u.id: u for u in users}
        self._tables = {t.id: t for t in tables}

        self._user_labels = []
        self._user_id_by_label = {}
        for user in users:
            label = _user_display(user)
            if label in self._user_id_by_label:
                label = f"{label} (id={user.id})"
            self._user_labels.append(label)
            self._user_id_by_label[label] = user.id

        self._table_labels = []
        self._table_id_by_label = {}
        for table in sorted(tables, key=lambda t: t.table_number):
            label = _table_display(table)
            if label in self._table_id_by_label:
                label = f"{label} (id={table.id})"
            self._table_labels.append(label)
            self._table_id_by_label[label] = table.id

        today = date.today()
        self._date_choices = [
            (today + timedelta(days=offset)).strftime(DATE_FMT) for offset in range(14)
        ]

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        pw = parent.winfo_toplevel()
        x = pw.winfo_rootx() + (pw.winfo_width() - self.winfo_width()) // 2
        y = pw.winfo_rooty() + (pw.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def _collect_data(self) -> dict[str, str]:
        user_label = self._user_var.get().strip()
        table_label = self._table_var.get().strip()
        user_id = self._user_id_by_label.get(user_label)
        table_id = self._table_id_by_label.get(table_label)
        if user_id is None:
            raise ValueError("Выберите пользователя из списка.")
        if table_id is None:
            raise ValueError("Выберите стол из списка.")
        return {
            "user_id": str(user_id),
            "table_id": str(table_id),
            "date": self._date_var.get().strip(),
            "start_time": self._start_var.get().strip(),
            "end_time": self._end_var.get().strip(),
            "guests_count": self._guests_var.get().strip(),
            "status": self._status_var.get().strip(),
        }

    def _save(self) -> None:
        try:
            data = self._collect_data()
            if self._on_save(data):
                self.destroy()
        except (ValueError, BackendError) as exc:
            _show_backend_error(exc)
        except TableNotAvailableError:
            messagebox.showerror(
                "Ошибка", "Этот стол уже занят на выбранное время!"
            )


# ---------------------------------------------------------------------------
# Вкладка «Бронирования»
# ---------------------------------------------------------------------------


class BookingsTab(CrudTab):
    def __init__(self, parent: ttk.Notebook, app: BookingApp) -> None:
        self._filter_date: date | None = None
        self._users_by_id: dict[int, User] = {}
        self._tables_by_id: dict[int, RestaurantTable] = {}
        self._table_id_by_label: dict[str, int] = {}
        super().__init__(parent, app)

    @property
    def entity_name(self) -> str:
        return "Бронирование"

    @property
    def columns(self) -> tuple[str, ...]:
        return (
            "id",
            "user_name",
            "table_number",
            "booking_date",
            "start_time",
            "end_time",
            "guests_count",
            "status",
        )

    @property
    def headings(self) -> dict[str, str]:
        return {
            "id": "ID",
            "user_name": "Пользователь",
            "table_number": "Стол",
            "booking_date": "Дата",
            "start_time": "Время начала",
            "end_time": "Время окончания",
            "guests_count": "Гостей",
            "status": "Статус",
        }

    def load_records(self, db: PostgresDriver) -> list[Booking]:
        self._users_by_id = {u.id: u for u in get_all_users(db)}
        self._tables_by_id = {t.id: t for t in get_all_tables(db)}
        self._rebuild_table_lookup()
        bookings = get_all_bookings(db)
        if self._filter_date is None:
            return bookings
        return [b for b in bookings if self._booking_date(b) == self._filter_date]

    def _rebuild_table_lookup(self) -> None:
        self._table_id_by_label = {}
        labels: list[str] = []
        for table in sorted(self._tables_by_id.values(), key=lambda t: t.table_number):
            label = _table_display(table)
            if label in self._table_id_by_label:
                label = f"{label} (id={table.id})"
            labels.append(label)
            self._table_id_by_label[label] = table.id
        if hasattr(self, "_avail_table_combo"):
            self._avail_table_combo.configure(values=labels)

    @staticmethod
    def _booking_date(record: Booking) -> date:
        return record.start_time.date()

    def _user_name_for(self, user_id: int) -> str:
        user = self._users_by_id.get(user_id)
        return _user_display(user) if user else f"id={user_id}"

    def _table_number_for(self, table_id: int) -> str:
        table = self._tables_by_id.get(table_id)
        return str(table.table_number) if table else f"id={table_id}"

    def row_values(self, record: Booking) -> tuple[Any, ...]:
        status = (
            record.status.value
            if isinstance(record.status, BookingStatus)
            else record.status
        )
        return (
            record.id,
            self._user_name_for(record.user_id),
            self._table_number_for(record.table_id),
            _format_date(record.start_time),
            _format_time(record.start_time),
            _format_time(record.end_time),
            record.guests_count,
            status,
        )

    def format_details(self, record: Booking) -> str:
        status = (
            record.status.value
            if isinstance(record.status, BookingStatus)
            else record.status
        )
        return (
            f"ID: {record.id}\n"
            f"Пользователь: {self._user_name_for(record.user_id)}\n"
            f"Стол: {self._table_number_for(record.table_id)}\n"
            f"Дата: {_format_date(record.start_time)}\n"
            f"Время начала: {_format_time(record.start_time)}\n"
            f"Время окончания: {_format_time(record.end_time)}\n"
            f"Гостей: {record.guests_count}\n"
            f"Статус: {status}\n"
            f"Создано: {record.created_at}\n"
            f"Обновлено: {record.updated_at}"
        )

    def form_fields_add(self) -> list[dict[str, Any]]:
        return []

    def form_fields_edit(self, record: Booking) -> list[dict[str, Any]]:
        return []

    def _open_add(self) -> None:
        BookingFormDialog(
            self,
            f"Добавить — {self.entity_name}",
            record=None,
            on_save=lambda data: self._save_add(data),
        )

    def _open_edit(self) -> None:
        record = self._get_selected_record()
        if record is None:
            return
        BookingFormDialog(
            self,
            f"Редактировать — {self.entity_name}",
            record=record,
            on_save=lambda data: self._save_edit(self.get_record_id(record), data),
        )

    def _build_control_panel_extras(self, right: ttk.Frame) -> None:
        ttk.Separator(right, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=10)
        ttk.Label(right, text="Фильтры и проверки", font=("", 10, "bold")).pack(
            anchor=tk.W, pady=(0, 6)
        )

        ttk.Label(right, text=f"Дата ({DATE_HINT}):").pack(anchor=tk.W)
        self._filter_date_var = tk.StringVar()
        ttk.Entry(right, textvariable=self._filter_date_var, width=24).pack(
            fill=tk.X, pady=(2, 6)
        )

        ttk.Button(right, text="Применить фильтр", command=self._apply_filter).pack(
            fill=tk.X, pady=2
        )
        ttk.Button(right, text="Сбросить фильтр", command=self._reset_filter).pack(
            fill=tk.X, pady=2
        )

        ttk.Separator(right, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)
        ttk.Label(right, text="Проверка доступности").pack(anchor=tk.W, pady=(0, 4))

        ttk.Label(right, text="Стол:").pack(anchor=tk.W)
        self._avail_table_var = tk.StringVar()
        self._avail_table_combo = ttk.Combobox(
            right,
            textvariable=self._avail_table_var,
            state="readonly",
            width=22,
        )
        self._avail_table_combo.pack(fill=tk.X, pady=(2, 4))

        ttk.Label(right, text=f"Время начала ({TIME_HINT}):").pack(anchor=tk.W)
        self._avail_start_var = tk.StringVar()
        ttk.Entry(right, textvariable=self._avail_start_var, width=24).pack(
            fill=tk.X, pady=(2, 4)
        )

        ttk.Label(right, text=f"Время окончания ({TIME_HINT}):").pack(anchor=tk.W)
        self._avail_end_var = tk.StringVar()
        ttk.Entry(right, textvariable=self._avail_end_var, width=24).pack(
            fill=tk.X, pady=(2, 6)
        )

        ttk.Button(
            right, text="Проверить доступность", command=self._check_availability
        ).pack(fill=tk.X, pady=2)

    def _apply_filter(self) -> None:
        raw = self._filter_date_var.get().strip()
        if not raw:
            messagebox.showwarning("Внимание", "Укажите дату для фильтра.")
            return
        try:
            self._filter_date = _parse_date(raw)
        except ValueError as exc:
            _show_backend_error(exc)
            return
        self.refresh()

    def _reset_filter(self) -> None:
        self._filter_date = None
        self._filter_date_var.set("")
        self.refresh()

    def _check_availability(self) -> None:
        table_label = self._avail_table_var.get().strip()
        table_id = self._table_id_by_label.get(table_label)
        if table_id is None:
            messagebox.showwarning("Внимание", "Выберите стол из списка.")
            return

        date_raw = self._filter_date_var.get().strip()
        if not date_raw:
            messagebox.showwarning(
                "Внимание",
                f"Укажите дату в поле фильтра ({DATE_HINT}).",
            )
            return

        try:
            day = _parse_date(date_raw)
            start = _combine_date_time(day, self._avail_start_var.get())
            end = _combine_date_time(day, self._avail_end_var.get())
            if end <= start:
                raise ValueError("Время окончания должно быть позже начала.")
        except ValueError as exc:
            _show_backend_error(exc)
            return

        try:
            with PostgresDriver() as db:
                available = check_table_availability(db, table_id, start, end)
        except BackendError as exc:
            _show_backend_error(exc)
            return

        if available:
            messagebox.showinfo(
                "Доступность",
                "Стол свободен на выбранную дату и интервал времени.",
            )
        else:
            messagebox.showwarning(
                "Доступность",
                "Стол занят на выбранную дату и интервал времени.",
            )

    @staticmethod
    def _build_create(data: dict[str, str]) -> BookingCreate:
        day = _parse_date(data["date"])
        start = _combine_date_time(day, data["start_time"])
        end = _combine_date_time(day, data["end_time"])
        if end <= start:
            raise ValueError("Время окончания должно быть позже начала.")
        return BookingCreate(
            user_id=int(data["user_id"]),
            table_id=int(data["table_id"]),
            start_time=start,
            end_time=end,
            guests_count=int(data["guests_count"]),
            status=BookingStatus(data["status"]),
        )

    @staticmethod
    def _build_update(data: dict[str, str]) -> BookingUpdate:
        day = _parse_date(data["date"])
        start = _combine_date_time(day, data["start_time"])
        end = _combine_date_time(day, data["end_time"])
        if end <= start:
            raise ValueError("Время окончания должно быть позже начала.")
        return BookingUpdate(
            user_id=int(data["user_id"]),
            table_id=int(data["table_id"]),
            start_time=start,
            end_time=end,
            guests_count=int(data["guests_count"]),
            status=BookingStatus(data["status"]),
        )

    def _ensure_table_available(
        self,
        db: PostgresDriver,
        table_id: int,
        start: datetime,
        end: datetime,
        *,
        exclude_booking_id: int | None = None,
    ) -> bool:
        if not check_table_availability(
            db, table_id, start, end, exclude_booking_id=exclude_booking_id
        ):
            messagebox.showerror(
                "Ошибка", "Этот стол уже занят на выбранное время!"
            )
            return False
        return True

    def on_add(self, db: PostgresDriver, data: dict[str, str]) -> bool:
        payload = self._build_create(data)
        if not self._ensure_table_available(
            db, payload.table_id, payload.start_time, payload.end_time
        ):
            return False
        try:
            create_booking(db, payload)
        except TableNotAvailableError:
            messagebox.showerror(
                "Ошибка", "Этот стол уже занят на выбранное время!"
            )
            return False
        self.refresh()
        return True

    def on_edit(
        self, db: PostgresDriver, record_id: int, data: dict[str, str]
    ) -> bool:
        payload = self._build_update(data)
        if not self._ensure_table_available(
            db,
            payload.table_id,  # type: ignore[arg-type]
            payload.start_time,  # type: ignore[arg-type]
            payload.end_time,  # type: ignore[arg-type]
            exclude_booking_id=record_id,
        ):
            return False
        try:
            if not update_booking(db, record_id, payload):
                messagebox.showwarning("Внимание", "Не удалось обновить бронь.")
                return False
        except TableNotAvailableError:
            messagebox.showerror(
                "Ошибка", "Этот стол уже занят на выбранное время!"
            )
            return False
        self.refresh()
        return True

    def on_delete(self, db: PostgresDriver, record_id: int) -> bool:
        return delete_booking(db, record_id)


# ---------------------------------------------------------------------------
# Главное приложение
# ---------------------------------------------------------------------------


class BookingApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Система бронирования")
        self.geometry("1100x620")
        self.minsize(900, 500)

        self._setup_style()
        self._init_database()
        self._build_ui()
        self._load_all_tabs()

    def _setup_style(self) -> None:
        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        elif "clam" in style.theme_names():
            style.theme_use("clam")

    def _init_database(self) -> None:
        try:
            check_tables()
        except BackendError as exc:
            messagebox.showerror(
                "Ошибка БД",
                f"Не удалось подключиться к базе данных:\n{exc}",
            )
            self.destroy()
            raise SystemExit(1) from exc

    def _build_ui(self) -> None:
        header = ttk.Frame(self, padding=(12, 10, 12, 0))
        header.pack(fill=tk.X)
        ttk.Label(
            header,
            text="Система бронирования ресторана",
            font=("Segoe UI", 14, "bold"),
        ).pack(anchor=tk.W)

        notebook = ttk.Notebook(self, padding=4)
        notebook.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        self.users_tab = UsersTab(notebook, self)
        self.tables_tab = TablesTab(notebook, self)
        self.bookings_tab = BookingsTab(notebook, self)

        notebook.add(self.users_tab, text="Пользователи")
        notebook.add(self.tables_tab, text="Столы")
        notebook.add(self.bookings_tab, text="Бронирования")

    def _load_all_tabs(self) -> None:
        for tab in (self.users_tab, self.tables_tab, self.bookings_tab):
            tab.refresh()


def main() -> None:
    app = BookingApp()
    app.mainloop()


if __name__ == "__main__":
    main()
