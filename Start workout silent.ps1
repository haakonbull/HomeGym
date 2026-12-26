# Starts a session with no window. "Start workout silent.vbs" runs this file.
# What the session prints goes to last_silent_workout.log.
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    $message = "uv was not found, and HomeGym needs it to run.`n`n" +
        "Install it as step 1 in README.md says. " +
        "Then sign out of Windows and in again, and try once more."
    # 16: the error icon. There is no window to print in.
    (New-Object -ComObject WScript.Shell).Popup($message, 0, "HomeGym", 16) | Out-Null
    exit 1
}

# cmd writes the log: Windows PowerShell takes a line on stderr for an error
# and would stop the session at the first one.
cmd /c "uv run python -m homegym > last_silent_workout.log 2>&1"
exit $LASTEXITCODE
