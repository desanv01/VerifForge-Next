# Pass through argv without invoking user-provided shell text.
$ErrorActionPreference = 'Stop'
& py.exe -3 -I -B (Join-Path $PSScriptRoot 'veriforge.py') @args
exit $LASTEXITCODE
