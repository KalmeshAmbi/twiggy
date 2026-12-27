param([int]$Port = 8011)

$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$root = $PWD.Path
$python = Join-Path $root '.venv\Scripts\python.exe'
$pg = Join-Path $root '.pg\pgsql\bin'
if (!(Test-Path -LiteralPath $python)) { throw 'Run uv sync --locked --all-groups first.' }
if (!(Test-Path -LiteralPath "$pg\pg_ctl.exe")) { throw 'This launcher requires the portable local PostgreSQL cluster.' }

& "$pg\pg_isready.exe" -h 127.0.0.1 -p 55432 -U twiggy -q
if ($LASTEXITCODE -ne 0) {
    & "$pg\pg_ctl.exe" start -D "$root\.pg\cluster" -l "$root\.pg\server.log" -o '-h 127.0.0.1 -p 55432' -w
    if ($LASTEXITCODE -ne 0) { throw 'Could not start the local database.' }
}

$env:TWIGGY_BASE_URL = "http://127.0.0.1:$Port"
$env:TWIGGY_MCP_URL = "$env:TWIGGY_BASE_URL/mcp"
$env:TWIGGY_ALLOWED_ORIGINS = '["' + $env:TWIGGY_BASE_URL + '"]'
$env:TWIGGY_DATABASE_URL = 'postgresql+asyncpg://twiggy@127.0.0.1:55432/twiggy_test'
$worker = Start-Process -FilePath $python -ArgumentList '-m','app.worker' -WindowStyle Hidden -PassThru
try {
    & $python -m uvicorn app.main:app --host 127.0.0.1 --port $Port
} finally {
    if (!$worker.HasExited) { Stop-Process -Id $worker.Id }
}
