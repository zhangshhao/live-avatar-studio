param([switch]$DownloadModels)
$ErrorActionPreference = 'Stop'
$taskRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Push-Location -LiteralPath $taskRoot
$oldPythonPath = $env:PYTHONPATH
try {
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw 'Install Python 3.12+ from python.org, then run setup again.' }
    if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) { throw 'Install Node.js 22 LTS or later, then run setup again.' }
    python -m pip install --target .bootstrap uv==0.9.12 --quiet --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { throw 'uv bootstrap failed' }
    $env:PYTHONPATH = Join-Path $taskRoot '.bootstrap'
    $env:UV_CACHE_DIR = Join-Path $taskRoot '.cache/uv'
    $env:UV_LINK_MODE = 'copy'
    python -m uv python install 3.12 --install-dir (Join-Path $taskRoot '.python')
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 installation failed' }
    $taskRuntime = Get-ChildItem -LiteralPath (Join-Path $taskRoot '.python') -Directory | Where-Object {$_.Name -like 'cpython-3.12.*'} | Sort-Object Name -Descending | Select-Object -First 1
    if (-not $taskRuntime) { throw 'Python 3.12 runtime not found' }
    python -m uv sync --frozen --no-install-project --python (Join-Path $taskRuntime.FullName 'python.exe')
    if ($LASTEXITCODE -ne 0) { throw 'Python dependencies failed to install' }
    Push-Location -LiteralPath (Join-Path $taskRoot 'frontend')
    try {
        npm.cmd ci --registry https://registry.npmjs.org --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw 'Frontend dependencies failed to install' }
        npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed' }
    } finally { Pop-Location }
    if ($DownloadModels) {
        & (Join-Path $taskRoot '.venv/Scripts/python.exe') scripts/download_motion.py
        if ($LASTEXITCODE -ne 0) { throw 'Motion model download failed. Run setup-motion.cmd to resume.' }
        & (Join-Path $taskRoot '.venv/Scripts/python.exe') scripts/download_models.py --profile all --pose
        if ($LASTEXITCODE -ne 0) { throw 'Model download failed. Rerun setup with -DownloadModels to resume.' }
    }
    Write-Output 'Setup completed. Run start.cmd to open the studio.'
} finally { $env:PYTHONPATH = $oldPythonPath; Pop-Location }
