@echo off
setlocal
set "OPEN_SHELF_LIVE_SHOWCASE=1"
call "%~dp0run_windows.bat" %*
exit /b %errorlevel%
