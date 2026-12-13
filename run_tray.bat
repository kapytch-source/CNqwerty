@echo off
rem Запуск layoutfix в трее: без окна терминала, значок в области уведомлений.
rem Управление: двойной клик по значку — пауза/возобновление; правый клик —
rem меню (Пауза/Возобновить, Открыть лог, Выход). Остановка: stop.bat работает.
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Нет окружения .venv — сначала выполните: uv sync
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m layoutfix --tray %*