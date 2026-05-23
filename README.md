# Система бронирования столов в ресторане (PostgreSQL + Python GUI)

Проект по разработке реляционной базы данных и десктопного интерфейса для управления бронированиями столов.

## Технологии
- **СУБД:** PostgreSQL
- **Язык разработки:** Python 3.11+
- **Библиотеки:** psycopg2-binary, tkinter (уровень GUI), python-dotenv

## Как запустить проект локально

### 1. Клонирование репозитория
```bash
git clone [https://github.com/arinalogic/Booking.git](https://github.com/arinalogic/Booking.git)
cd Booking

### 2. Настройка окружения
Создайте файл .env в корневой директории на основе шаблона .env.example и укажите ваши данные для подключения к PostgreSQL:
DB_HOST=localhost
DB_PORT=5432
DB_NAME=booking
DB_USER=postgres
DB_PASSWORD=ваш_пароль

### 3. Установка зависимостей
Рекомендуется использовать виртуальное окружение:
python -m venv venv
source venv/bin/activate  # Для macOS/Linux
.\venv\Scripts\Activate.ps1 # Для Windows (PowerShell)

pip install -r requirements.txt

### 4. Запуск приложения
Перед запуском убедитесь, что СУБД PostgreSQL запущена и база данных создана.
python run_gui.py