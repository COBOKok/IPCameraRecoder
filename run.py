"""Запуск из исходников: python run.py (или pythonw run.py без консоли)."""
import sys

from camera_app.app import main

if __name__ == "__main__":
    sys.exit(main())
