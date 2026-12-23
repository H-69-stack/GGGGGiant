@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist "giant_tube.pid" goto NO_PID
set "PID="
set /p PID=<giant_tube.pid
if defined PID taskkill /F /PID %PID% >nul 2>&1
if defined PID echo Stopped service (PID %PID%)
del /f /q giant_tube.pid >nul 2>&1
goto FALLBACK

:NO_PID
echo No running service pid file found (giant_tube.pid)

:FALLBACK
REM Cleanup any leftover processes launched from this install directory
set "INST=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$root = ($env:INST).TrimEnd('\') + '\'; Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase) -and $_.Name -in @('python.exe','pythonw.exe','GiantTubeApp.exe') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
if not errorlevel 1 goto DONE
for /f "tokens=2 delims==" %%i in ('wmic process where "ExecutablePath like '%INST:\=\\%%%%' and (Name='python.exe' or Name='pythonw.exe' or Name='GiantTubeApp.exe')" get ProcessId /format:value 2^>nul ^| find "="') do taskkill /F /PID %%i >nul 2>&1

:DONE
if /I "%1"=="wait" pause
endlocal
