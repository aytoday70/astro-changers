@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Creating Python virtual environment...
  py -3 -m venv .venv
  if errorlevel 1 goto :error
)
call ".venv\Scripts\activate.bat"
python -m pip install --upgrade pip
if errorlevel 1 goto :error
python -m pip install -r requirements.txt
if errorlevel 1 goto :error
echo.
echo Starting Astro Changers Detective Lab...
echo Open http://127.0.0.1:5000 in your browser.
echo Keep this terminal window open while using the site.
python backend_detector.py
goto :end
:error
echo.
echo Setup failed. Please check that Python 3.10+ is installed and the computer is online.
pause
:end
endlocal
