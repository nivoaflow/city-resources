@echo off
rem Copy the rebuilt database to the Unraid server, where the toronto.lazypandas.net container reads it.
rem Copies to a temporary name first and then renames, so the site never sees a half-copied file.
rem Run after normalize.py (refresh.cmd calls this at the end).
setlocal
set SRC=%~dp0..\data\city_resources.db
set DEST=Z:\appdata\city-resources\data
if not exist "%DEST%" mkdir "%DEST%"
copy /Y "%SRC%" "%DEST%\city_resources.db.new" >nul || (echo copy to %DEST% failed & exit /b 1)
move /Y "%DEST%\city_resources.db.new" "%DEST%\city_resources.db" >nul || (echo rename failed & exit /b 1)
echo database copied to %DEST%
