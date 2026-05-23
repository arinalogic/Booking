"""
Точка входа для запуска графического интерфейса системы бронирования.

Использование:
    python run_gui.py
"""

if __name__ == "__main__":
    try:
        from gui import main

        main()
    except ImportError as e:
        print(f"Ошибка импорта: {e}")
        print("Убедитесь, что все зависимости установлены: pip install -r requirements.txt")
    except Exception as e:
        print(f"Ошибка запуска приложения: {e}")
