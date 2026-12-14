@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "mode="
if /i "%~1"=="--wallet" set "mode=--wallet"
if /i "%~1"=="--self-test" set "mode=--self-test"
where.exe py.exe >nul 2>nul
if errorlevel 1 goto python
py -3 -I -B -X utf8 app.py %mode%
goto done
:python
where.exe python.exe >nul 2>nul
if errorlevel 1 goto missing
python -I -B -X utf8 app.py %mode%
goto done
:missing
echo Install Python 3 from https://www.python.org/downloads/windows/
popd
if not defined CI pause
exit /b 1
:done
set "result=%errorlevel%"
popd
if not "%result%"=="0" if not defined CI pause
exit /b %result%
