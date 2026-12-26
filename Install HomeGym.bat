@echo off
rem Sets HomeGym up, checks that it works, and puts an icon on your own Start
rem menu. Run it again after you have moved this folder, or when something has
rem stopped working. It never changes a workout file that is there.
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 (
  echo uv was not found, and HomeGym needs it to run.
  echo Install it as step 1 in README.md says.
  echo Then sign out of Windows and in again, and try once more.
  echo.
  pause
  exit /b 1
)
echo Setting up HomeGym.
echo Fetching what it needs. The first time this downloads from the internet
echo and may take a minute or two. Leave this window open.
echo.
uv sync
if errorlevel 1 (
  echo.
  echo Not everything could be fetched. The message above explains what.
  echo Check that you are on the internet, close HomeGym if it is open, and
  echo double-click Install HomeGym again.
  echo.
  pause
  exit /b 1
)
echo.
uv run python -m homegym.install
set result=%errorlevel%
rem Keep the window open, so what it says can be read.
echo.
pause
exit /b %result%
