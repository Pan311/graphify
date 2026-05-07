# fix-graphify-path.ps1
# Adds the Python user-scripts dir (where pip --user puts graphify.exe) to the
# User PATH persistently, and into the current session, then verifies graphify
# is callable. Idempotent.

$ErrorActionPreference = 'Stop'

$scriptsDir = & python -c "import sysconfig; print(sysconfig.get_path('scripts', f'{sysconfig.get_default_scheme()}_user'))"
$scriptsDir = $scriptsDir.Trim()

if (-not (Test-Path $scriptsDir)) {
    Write-Host "ERROR: Python user-scripts dir does not exist: $scriptsDir" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path (Join-Path $scriptsDir 'graphify.exe'))) {
    Write-Host "WARN: graphify.exe not found in $scriptsDir" -ForegroundColor Yellow
    Write-Host "Run install-graphify-global.ps1 first to install graphify." -ForegroundColor Yellow
    exit 1
}

# 1. Persistent (User scope) — survives reboots and new shells
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if ($userPath -and ($userPath -split ';' -contains $scriptsDir)) {
    Write-Host "[OK]   User PATH already contains: $scriptsDir" -ForegroundColor Green
} else {
    $newUserPath = if ($userPath) { "$userPath;$scriptsDir" } else { $scriptsDir }
    [Environment]::SetEnvironmentVariable('Path', $newUserPath, 'User')
    Write-Host "[OK]   Added to User PATH: $scriptsDir" -ForegroundColor Green
    Write-Host "       (new terminals will pick this up automatically)"
}

# 2. Current session — so the next command works without restart
if (($env:PATH -split ';') -notcontains $scriptsDir) {
    $env:PATH = "$env:PATH;$scriptsDir"
    Write-Host "[OK]   Added to current session PATH" -ForegroundColor Green
} else {
    Write-Host "[OK]   Already on session PATH" -ForegroundColor Green
}

# 3. Verify
$cmd = Get-Command graphify -ErrorAction SilentlyContinue
if ($cmd) {
    Write-Host ''
    Write-Host "graphify is now callable: $($cmd.Source)" -ForegroundColor Cyan
} else {
    Write-Host ''
    Write-Host 'WARN: graphify still not resolving. Try opening a new terminal.' -ForegroundColor Yellow
}
