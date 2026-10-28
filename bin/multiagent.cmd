@echo off
rem ============================================================================
rem  MultiAgent launcher.  Run add-to-path.cmd once (in the folder above this one),
rem  then type "multiagent" in any new Command Prompt or PowerShell window.
rem    multiagent                       open the app in the current folder
rem    multiagent -w C:\my\project      work in another folder
rem    multiagent --help                all options
rem ============================================================================
setlocal
for %%I in ("%~dp0..") do set "MA_ROOT=%%~fI"
if not exist "%MA_ROOT%\multiagent\__main__.py" goto :nofiles

rem The app lives in MA_ROOT: put it on Python's import path for this run only.
if defined PYTHONPATH goto :haspypath
set "PYTHONPATH=%MA_ROOT%"
goto :pathdone
:haspypath
set "PYTHONPATH=%MA_ROOT%;%PYTHONPATH%"
:pathdone
rem Python 3.11+: don't let files in your project folder shadow the app's packages.
set "PYTHONSAFEPATH=1"

rem Pick a Python that already has the packages: the "py" launcher first, then "python".
set "PYCMD="
where py >nul 2>nul
if errorlevel 1 goto :trypython
py -3 -c "import requests, rich" >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3"
:trypython
if defined PYCMD goto :run
where python >nul 2>nul
if errorlevel 1 goto :probeany
python -c "import requests, rich" >nul 2>nul
if not errorlevel 1 set "PYCMD=python"
:probeany
if defined PYCMD goto :run

rem No Python has the packages yet: use one that runs, so MultiAgent can say what to install.
where py >nul 2>nul
if errorlevel 1 goto :anypython
py -3 -c "pass" >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3"
:anypython
if defined PYCMD goto :run
where python >nul 2>nul
if errorlevel 1 goto :nopython
python -c "pass" >nul 2>nul
if not errorlevel 1 set "PYCMD=python"
if defined PYCMD goto :run

:nopython
echo Python was not found.
echo Install Python 3.9 or newer from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" in the installer, then try again.
exit /b 9009

:run
%PYCMD% -m multiagent %*
exit /b %errorlevel%

:nofiles
echo MultiAgent's files were not found next to this launcher.
echo Expected: "%MA_ROOT%\multiagent"
echo Keep the "bin" folder inside the extracted MultiAgent folder.
exit /b 1
rem Updated 2026-10-28
