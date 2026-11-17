# Launch the isolated preview; this does not start the original strategy worker.
$ErrorActionPreference = 'Stop'
$toolkitRoot = Split-Path -Parent $PSScriptRoot
$commonGit = (& git -C $toolkitRoot rev-parse --path-format=absolute --git-common-dir).Trim()
$originalRoot = Split-Path -Parent $commonGit
$toolkitPython = Join-Path $originalRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $toolkitPython)) {
    throw 'Project Python environment was not found. Install project dependencies first.'
}
Start-Process -FilePath $toolkitPython -ArgumentList @('-m', 'app.toolkit_preview') `
    -WorkingDirectory $toolkitRoot -WindowStyle Normal
