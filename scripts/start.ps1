param([switch]$OpenBrowser, [ValidateSet("", "xmax")][string]$Page = "")
$ErrorActionPreference = 'Stop'
$taskRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$taskPython = Join-Path $taskRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Python environment missing. Run setup.cmd first.' }
if (-not (Test-Path -LiteralPath (Join-Path $taskRoot 'frontend/dist/index.html'))) { throw 'Frontend build missing. Run setup.cmd first.' }
Push-Location -LiteralPath $taskRoot
try {
    $configText = & $taskPython -c 'import json; from backend.config import Settings; s=Settings(); print(json.dumps(dict(port=s.port,host=s.host)))'
    if ($LASTEXITCODE -ne 0) { throw 'Unable to read studio settings.' }
    $taskConfig = $configText | ConvertFrom-Json
    $taskUrl = 'http://127.0.0.1:' + $taskConfig.port
    try {
        $health = Invoke-RestMethod -Uri ($taskUrl + '/api/health') -TimeoutSec 2
    } catch { $health = $null }
    if ($health -and $health.service -eq 'live-avatar-studio') {
        Write-Output ('Studio already running: ' + $taskUrl)
        if ($OpenBrowser) { Start-Process ($taskUrl + $(if ($Page) { "/" + $Page } else { "" })) }
        exit 0
    }
    New-Item -ItemType Directory -Path (Join-Path $taskRoot 'logs') -Force | Out-Null
    $taskProcess = Start-Process -FilePath $taskPython -ArgumentList @('-m','backend') -WorkingDirectory $taskRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $taskRoot 'logs/server-stdout.log') -RedirectStandardError (Join-Path $taskRoot 'logs/server-stderr.log')
    New-Item -ItemType Directory -Path (Join-Path $taskRoot 'data') -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $taskRoot 'data/server.pid') -Value $taskProcess.Id -Encoding ascii
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        if ($taskProcess.HasExited) { throw ('Studio exited. Read ' + (Join-Path $taskRoot 'logs/server-stderr.log')) }
        try {
            $health = Invoke-RestMethod -Uri ($taskUrl + '/api/health') -TimeoutSec 1
            if ($health.ok -and $health.service -eq 'live-avatar-studio') {
                Write-Output ('Studio ready: ' + $taskUrl)
                if ($OpenBrowser) { Start-Process $taskUrl }
                exit 0
            }
        } catch { }
        Start-Sleep -Milliseconds 250
    }
    throw 'Startup timed out. Inspect logs/server-stderr.log.'
} finally { Pop-Location }
