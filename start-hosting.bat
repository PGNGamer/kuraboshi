@echo off
rem Starts the game hosting system in practice mode on this PC. Double-click this file.
cd /d "%~dp0"
set KURABOSHI_EDITION=hosting
where py >nul 2>nul
if errorlevel 1 (
  echo Python is not installed. Get it from https://www.python.org/downloads/ and run this again.
  pause
  exit /b 1
)
if not exist .venv (
  echo First start: setting things up. This takes a minute and needs the internet.
  py -3 -m venv .venv
  if errorlevel 1 goto fail
)
.venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto fail
rem Open the browser a few seconds from now, once Kuraboshi is up.
start "" /min cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8720"
.venv\Scripts\python -m kuraboshi
pause
exit /b 0
:fail
echo Something went wrong while setting up. Copy the text above and send it to Claude.
pause
exit /b 1
