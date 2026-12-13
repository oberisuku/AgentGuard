[CmdletBinding()]
param(
    [ValidateSet('spaces', 'split')][string]$Mode = 'spaces',
    [ValidateRange(1, 65535)][int]$Port = 8080,
    [string]$ListenAddress = '127.0.0.1',
    [string]$DataRoot = '',
    [switch]$Install,
    [switch]$BuildHooks,
    [switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$serverRoot = Join-Path $repoRoot 'server'
$pythonPath = Join-Path $serverRoot '.venv/Scripts/python.exe'
if (-not $DataRoot) { $DataRoot = Join-Path $serverRoot 'data/local' }
$DataRoot = [IO.Path]::GetFullPath($DataRoot)
if ($Install) {
    if (-not (Test-Path -LiteralPath $pythonPath)) {
        & py -3.11 -m venv (Join-Path $serverRoot '.venv')
        if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 venv creation failed' }
    }
    & $pythonPath -m pip install -e "$serverRoot[dev]"
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed' }
}
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Create server/.venv with Python 3.11 or run with -Install' }
& $pythonPath -B -c "import sys; import fastapi, uvicorn, mcp, httpx; assert sys.version_info >= (3, 10)"
if ($LASTEXITCODE -ne 0) { throw 'Python version or server dependencies are unavailable' }
if ($BuildHooks) {
    $compiler = Join-Path $repoRoot 'extension/hooks/node_modules/typescript/bin/tsc'
    if (-not (Test-Path -LiteralPath $compiler)) { throw 'Install extension/hooks dependencies before -BuildHooks' }
    & node $compiler --noEmitOnError -p (Join-Path $repoRoot 'extension/hooks/tsconfig.json')
    if ($LASTEXITCODE -ne 0) { throw 'Hook TypeScript build failed' }
    & node (Join-Path $repoRoot 'extension/hooks/scripts/build-info.mjs')
    if ($LASTEXITCODE -ne 0) { throw 'Hook build identity failed' }
}
if ($CheckOnly) {
    [pscustomobject]@{ mode = $Mode; workers = 1; data_root = $DataRoot; port = $Port; python = $pythonPath } | ConvertTo-Json
    return
}
New-Item -ItemType Directory -Path $DataRoot -Force | Out-Null
function New-LocalToken {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return [Convert]::ToBase64String($bytes)
}
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:WEB_CONCURRENCY = '1'
$env:UVICORN_WORKERS = '1'
$env:AGENTGUARD_DB = Join-Path $DataRoot 'legacy.sqlite'
$env:AGENTGUARD_SPACES_DIR = Join-Path $DataRoot 'spaces'
$env:AGENTGUARD_RULES_DIR = Join-Path $repoRoot 'extension/rules'
if ($Mode -eq 'spaces') {
    if (-not $env:AGENTGUARD_BOOTSTRAP_TOKEN) {
        $env:AGENTGUARD_BOOTSTRAP_TOKEN = New-LocalToken
        Write-Host "New local bootstrap token (keep private): $env:AGENTGUARD_BOOTSTRAP_TOKEN"
    }
    if ($env:AGENTGUARD_BOOTSTRAP_TOKEN.Length -lt 32) { throw 'Bootstrap token must contain at least 32 characters' }
    $entryPoint = 'app.spaces:app'
} else {
    $env:AGENTGUARD_AUTH_MODE = 'split'
    if (-not $env:AGENTGUARD_ADMIN_TOKEN) {
        $env:AGENTGUARD_ADMIN_TOKEN = New-LocalToken
        Write-Host "New local admin token (keep private): $env:AGENTGUARD_ADMIN_TOKEN"
    }
    if (-not $env:AGENTGUARD_EXEC_TOKEN) {
        $env:AGENTGUARD_EXEC_TOKEN = New-LocalToken
        Write-Host "New local execution token (keep private): $env:AGENTGUARD_EXEC_TOKEN"
    }
    if ($env:AGENTGUARD_ADMIN_TOKEN -eq $env:AGENTGUARD_EXEC_TOKEN) { throw 'Admin and execution credentials must differ' }
    $entryPoint = 'app.main:app'
}
Write-Host "Starting one Hub worker; data: $DataRoot; console: http://localhost:$Port/ui/"
Push-Location $serverRoot
try {
    & $pythonPath -B -m uvicorn $entryPoint --host $ListenAddress --port $Port --workers 1
    if ($LASTEXITCODE -ne 0) { throw "Hub exited with status $LASTEXITCODE" }
} finally { Pop-Location }
