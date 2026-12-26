@echo off
rem Opens the example workout file in the editor. Your own file is not touched,
rem and a session never reads the example.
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
rem Port 0 picks a free port, so it can be open beside the editor of your own file.
uv run python -m homegym.edit --path examples\example_workouts.json --port 0
rem After an error, keep the window open so it can be read.
if errorlevel 1 (
  echo.
  echo Something went wrong. The message above explains what.
  pause
)
