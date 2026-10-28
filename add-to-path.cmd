@echo off
rem ============================================================================
rem  MultiAgent - put the "multiagent" command on your PATH.
rem    add-to-path.cmd          add the bin folder next to this file to your user PATH
rem    add-to-path.cmd remove   take it off again
rem  Only your user PATH is changed (never the system PATH), and your old PATH
rem  is saved to a backup file first. Open a NEW terminal window afterwards.
rem  Add /q to skip the questions and the final "press a key" pause.
rem ============================================================================
setlocal
set "MA_ROOT=%~dp0"
if not exist "%MA_ROOT%multiagent\__main__.py" goto :nofiles
if not exist "%MA_ROOT%bin\multiagent.cmd" goto :nofiles

set "MA_FLAG=--add-to-path"
if /i "%~1"=="remove" set "MA_FLAG=--remove-from-path"
set "MA_QUIET="
if /i "%~1"=="/q" set "MA_QUIET=/q"
if /i "%~2"=="/q" set "MA_QUIET=/q"

call "%MA_ROOT%bin\multiagent.cmd" %MA_FLAG% %MA_QUIET%
set "MA_RC=%errorlevel%"
echo.
if not defined MA_QUIET pause
exit /b %MA_RC%

:nofiles
echo MultiAgent's files were not found next to this script.
echo Extract the whole zip first, then run add-to-path.cmd from the extracted folder.
echo.
pause
exit /b 1
rem Updated 2026-10-28
