@echo off
setlocal
set D=%USERPROFILE%\m8-mcp
set PY=%D%\.venv\Scripts\python.exe
set CLAUDE=%USERPROFILE%\.local\bin\claude.exe
echo Stopping any running m8 server (Claude Code starts it in the background) ...
taskkill /IM m8-mcp.exe /F >nul 2>&1
timeout /t 1 >nul
echo [1/4] Installing m8-mcp package into %D%\.venv ...
"%PY%" -m pip install --upgrade --force-reinstall --no-deps "%~dp0."
"%PY%" -m pip install --quiet "%~dp0."
if errorlevel 1 goto fail
echo.
"%PY%" -c "import importlib.metadata as m; print('Installed m8-mcp', m.version('m8-mcp'))"
echo.
echo [2/4] Running tests against the M8 simulator ...
"%PY%" -m pip install --quiet pytest
"%PY%" -m pytest -q "%~dp0tests"
echo.
echo [3/4] Registering with Claude Code (user scope, all folders) ...
"%CLAUDE%" mcp remove m8 -s local >nul 2>&1
"%CLAUDE%" mcp remove m8 -s user >nul 2>&1
"%CLAUDE%" mcp add m8 -s user -- "%D%\.venv\Scripts\m8-mcp.exe"
echo.
echo [4/4] Installing the m8 skill ...
if not exist "%USERPROFILE%\.claude\skills\m8" mkdir "%USERPROFILE%\.claude\skills\m8"
copy /Y "%~dp0skill\m8\SKILL.md" "%USERPROFILE%\.claude\skills\m8\" >nul
echo.
echo Done. Restart claude. Try: "open track 1's phrase and write a four-on-the-floor kick"
pause
exit /b 0
:fail
echo Install failed - paste the output above to Claude.
pause
