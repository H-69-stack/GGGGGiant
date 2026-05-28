@echo off
title Giant Tube App
echo Starting Giant Tube App...
echo.

:: Start backend with conda environment
echo [1/2] Starting Flask backend (port 5000)...
start "Giant Tube Backend" cmd /c "cd /d C:\giant_prj\giant_tube_app\backend && conda run -n giant_tube python app.py"

:: Wait a moment for backend to initialize
timeout /t 3 /nobreak > nul

:: Start frontend
echo [2/2] Starting Vite frontend (port 3000)...
start "Giant Tube Frontend" cmd /c "cd /d C:\giant_prj\giant_tube_app\frontend && npx vite"

echo.
echo ========================================
echo   Backend:  http://localhost:5000
echo   Frontend: http://localhost:3000
echo ========================================
echo.
echo Press any key to stop all services...
pause > nul

:: Kill both processes
taskkill /fi "windowtitle eq Giant Tube Backend" /f > nul 2>&1
taskkill /fi "windowtitle eq Giant Tube Frontend" /f > nul 2>&1
echo Services stopped.
