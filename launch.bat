@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Setting up Vector2KRL. This requires Python 3.10 or newer and an internet connection.
    where py.exe >nul 2>nul
    if not errorlevel 1 (
        py -3 -m venv ".venv"
    ) else (
        python -m venv ".venv"
    )
    if errorlevel 1 goto setup_error
)

".venv\Scripts\python.exe" -c "import sys; assert sys.version_info >= (3, 10); import tkinter; tkinter.Tcl()" >nul 2>nul
if errorlevel 1 (
    echo Python 3.10 or newer with a working Tkinter installation is required.
    echo Repair Python and remove this folder's .venv before trying again.
    pause
    exit /b 1
)

rem The marker is written only after a complete installation. A changed
rem requirements file or an interrupted installation triggers a retry.
".venv\Scripts\python.exe" -c "import hashlib,pathlib,sys; r=pathlib.Path('requirements.txt').read_bytes(); p=pathlib.Path('.venv/vector2krl-requirements.sha256'); sys.exit(0 if p.is_file() and p.read_text().strip()==hashlib.sha256(r).hexdigest() else 1)" >nul 2>nul
if errorlevel 1 goto install_dependencies
".venv\Scripts\python.exe" -c "import shapely, ezdxf, fitz, PIL, numpy, scipy, skimage, fontTools, pytesseract" >nul 2>nul
if errorlevel 1 goto install_dependencies
goto run_app

:install_dependencies
echo Installing or repairing application dependencies. Please wait...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo Dependency installation failed. Check the messages above and your internet connection, then retry.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -c "import hashlib,pathlib; pathlib.Path('.venv/vector2krl-requirements.sha256').write_text(hashlib.sha256(pathlib.Path('requirements.txt').read_bytes()).hexdigest())"
if errorlevel 1 goto setup_error

:run_app
if not exist ".venv\Scripts\pythonw.exe" goto setup_error
start "" ".venv\Scripts\pythonw.exe" "%~dp0app_launcher.pyw"
exit /b 0

:setup_error
echo Setup could not be completed. Install or repair Python with Tkinter and try again.
pause
exit /b 1
