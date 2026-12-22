$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not $env:PMT_OWNER_PASSWORD) { throw "Set PMT_OWNER_PASSWORD before starting" }
$listen = if ($env:PMT_HOST) { $env:PMT_HOST } else { "127.0.0.1" }
$port = if ($env:PMT_PORT) { $env:PMT_PORT } else { "8000" }
python -m uvicorn service:app --host $listen --port $port
