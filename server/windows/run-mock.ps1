$env:SDRSCAN_BACKEND = "mock"
& (Join-Path $PSScriptRoot "run.ps1") @args
