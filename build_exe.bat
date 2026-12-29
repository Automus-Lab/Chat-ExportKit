@echo off
rem Rebuild ViberExportTool.exe from src\ (needs .NET SDK, internet once
rem for the reference-assemblies package). The exe itself needs no install.
cd /d "%~dp0"
dotnet build src\ViberExportTool.csproj -c Release -o dist
if errorlevel 1 goto :fail
copy /y dist\ViberExportTool.exe . >nul
copy /y dist\ViberExportTool.exe.config . >nul
echo Built ViberExportTool.exe
pause
exit /b 0
:fail
echo Build failed - is the .NET SDK installed?
pause
exit /b 1
