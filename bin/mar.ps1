#requires -Version 5.1
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
$kitRoot = Split-Path -Parent $PSScriptRoot
$marPy = $env:MAR_PYTHON
if (-not ($marPy -and (Test-Path -LiteralPath $marPy))) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $marPy = $cmd.Source }
}
if (-not $marPy) {
    [Console]::Error.WriteLine("[mar] Python not found. Set MAR_PYTHON or add python to PATH.")
    exit 2
}
& $marPy (Join-Path $kitRoot "tools\mar.py") @args
exit $LASTEXITCODE
