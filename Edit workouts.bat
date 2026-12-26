@echo off
rem Opens your workout file in the editor, or your workbook in Excel if you use
rem one.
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
uv run python -m homegym.edit_workouts
rem After an error, keep the window open so it can be read.
if errorlevel 1 (
  echo.
  echo Something went wrong. The message above explains what.
  pause
)
