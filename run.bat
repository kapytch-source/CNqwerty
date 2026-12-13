@echo off
rem Запуск layoutfix: автоконвертация слов из неверной раскладки.
rem Остановка работающего экземпляра: Ctrl+C в этом окне или stop.bat.
rem Аргументы передаются программе: run.bat --dry-run, run.bat -v и т.д.
cd /d "%~dp0"
uv run python -m layoutfix %*
set RC=%errorlevel%
echo.
pause
exit /b %RC%