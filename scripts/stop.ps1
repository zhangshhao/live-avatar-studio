$ErrorActionPreference = 'Stop'
$taskRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$taskPython = Join-Path $taskRoot '.venv/Scripts/python.exe'
Push-Location -LiteralPath $taskRoot
try {
    $configText = & $taskPython -c 'import json; from backend.config import Settings; s=Settings(); print(json.dumps({"port":s.port,"data_dir":str(s.data_dir.resolve())}))'
    if ($LASTEXITCODE -ne 0) { throw 'Unable to read studio settings.' }
    $taskConfig = $configText | ConvertFrom-Json
    $taskTokenFile = Join-Path $taskConfig.data_dir 'control.token'
    if (-not (Test-Path -LiteralPath $taskTokenFile)) { throw 'Control token missing. No process was stopped.' }
    $taskToken = (Get-Content -LiteralPath $taskTokenFile -Raw).Trim()
    $taskUrl = 'http://127.0.0.1:' + $taskConfig.port
    Invoke-RestMethod -Method Post -Uri ($taskUrl + '/api/admin/shutdown') -Headers @{'X-Studio-Control'=$taskToken} -TimeoutSec 5 | Out-Null
    Write-Output 'Graceful shutdown requested. Current GPU work will finish before the process exits.'
} finally { Pop-Location }
