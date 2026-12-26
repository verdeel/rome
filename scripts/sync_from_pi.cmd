@echo off
setlocal EnableExtensions

:: One-click calibration & Mainsail UI state sync from Pi (192.168.0.52) -> GitHub.
:: Pulls host-owned printer.cfg, moonraker.conf, ratos-variables.cfg, and cleaned mainsail_ui_state.json
:: into rome/reference/, commits ONLY rome/reference/ if changed, and pushes to origin on the active branch.

set "SCRIPT_DIR=%~dp0"
pushd "%SCRIPT_DIR%" >nul 2>&1

echo === V-Core 3.1 + ROME: One-Click Sync from Pi to GitHub ===
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%pull_calibration.ps1" -AutoPush %*
set "EXIT_CODE=%ERRORLEVEL%"

popd >nul 2>&1

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] Sync from Pi failed ^(exit code %EXIT_CODE%^). Review the message above.
    timeout /t 25 || pause
    exit /b %EXIT_CODE%
)

echo.
echo [OK] Calibration and Mainsail UI sync complete.
timeout /t 3 >nul 2>&1
exit /b 0

