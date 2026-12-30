@echo off
rem Viber Export Tool - double-click runs "list"; pass arguments for more.
rem Examples:  run_viber_export.bat export --chat "Group Name"
setlocal
cd /d "%~dp0"
if "%~1"=="" (
  py viber_export.py list
) else (
  py viber_export.py %*
)
echo.
pause
