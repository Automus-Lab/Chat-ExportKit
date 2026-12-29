@echo off
rem Viber Export Tool - portable launcher (no install).
cd /d "%~dp0"
where pyw >nul 2>nul
if %errorlevel%==0 (
  start "" pyw viber_export_app.py
) else (
  py viber_export_app.py
  pause
)
