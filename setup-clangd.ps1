# setup-clangd.ps1
# Installs LLVM (which includes clangd.exe) on Windows. Required before
# Phase 2 / `python -m graphify.code_intel cpp-index` will work.
#
# Tries: winget -> direct GitHub release download.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\setup-clangd.ps1

[CmdletBinding()]
param(
    [string]$Version = '19.1.7'   # only used by the direct-download fallback
)

$ErrorActionPreference = 'Stop'

function Step($msg) { Write-Host ''; Write-Host "==> $msg" -ForegroundColor Cyan }
function Ok($msg)   { Write-Host "    [OK]   $msg" -ForegroundColor Green }
function Warn($msg) { Write-Host "    [WARN] $msg" -ForegroundColor Yellow }
function Fail($msg) { Write-Host "    [FAIL] $msg" -ForegroundColor Red }

Write-Host ''
Write-Host 'clangd setup (Phase 2 prerequisite)' -ForegroundColor Magenta

# ---------- 1. Already installed? --------------------------------------------
Step 'Checking for existing clangd'
$existing = Get-Command clangd -ErrorAction SilentlyContinue
if ($existing) {
    Ok "clangd already on PATH: $($existing.Source)"
    & clangd --version | Select-Object -First 1
    exit 0
}

# Common install dirs (clangd not on PATH but already installed)
$candidates = @(
    'C:\Program Files\LLVM\bin\clangd.exe',
    'C:\LLVM\bin\clangd.exe',
    "$env:LOCALAPPDATA\Programs\LLVM\bin\clangd.exe"
)
foreach ($c in $candidates) {
    if (Test-Path $c) {
        $bin = Split-Path -Parent $c
        Warn "Found clangd at $c but its dir is not on PATH."
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        if ($userPath -split ';' -notcontains $bin) {
            [Environment]::SetEnvironmentVariable('Path', "$userPath;$bin", 'User')
            $env:PATH = "$env:PATH;$bin"
            Ok "Added $bin to User PATH (and current session)"
        }
        & "$c" --version | Select-Object -First 1
        exit 0
    }
}

# ---------- 2. Try winget ----------------------------------------------------
if (Get-Command winget -ErrorAction SilentlyContinue) {
    Step 'Installing LLVM via winget'
    & winget install --silent --exact --id LLVM.LLVM --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE -eq 0) {
        Ok 'winget install completed'
        # winget normally adds to PATH but the current session won't see it
        $bin = 'C:\Program Files\LLVM\bin'
        if (Test-Path "$bin\clangd.exe") {
            if (($env:PATH -split ';') -notcontains $bin) {
                $env:PATH = "$env:PATH;$bin"
                Ok "Added $bin to current-session PATH"
            }
            $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
            if (-not $userPath -or ($userPath -split ';' -notcontains $bin)) {
                $newUser = if ($userPath) { "$userPath;$bin" } else { $bin }
                [Environment]::SetEnvironmentVariable('Path', $newUser, 'User')
                Ok 'Added to persistent User PATH'
            }
            & "$bin\clangd.exe" --version | Select-Object -First 1
            Write-Host ''
            Write-Host 'Done. Open a fresh terminal so PATH propagates everywhere.' -ForegroundColor Green
            exit 0
        }
    } else {
        Warn "winget exit code $LASTEXITCODE — falling through to direct download."
    }
} else {
    Warn 'winget not available — falling through to direct download.'
}

# ---------- 3. Direct download from GitHub releases --------------------------
Step "Downloading LLVM $Version installer"
$url = "https://github.com/llvm/llvm-project/releases/download/llvmorg-$Version/LLVM-$Version-win64.exe"
$dest = Join-Path $env:TEMP "LLVM-$Version-win64.exe"
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing
    Ok "downloaded to $dest"
} catch {
    Fail "Could not download LLVM installer: $($_.Exception.Message)"
    Fail "Install manually from https://releases.llvm.org/ and re-run this script."
    exit 1
}

Step 'Running LLVM installer (silent, this may take a minute)'
$proc = Start-Process -FilePath $dest -ArgumentList '/S' -Wait -PassThru
if ($proc.ExitCode -ne 0) {
    Fail "LLVM installer exit code $($proc.ExitCode). Try installing manually."
    exit 1
}
Ok 'LLVM installer finished'

# Sometimes the silent installer doesn't add PATH; do it ourselves.
$bin = 'C:\Program Files\LLVM\bin'
if (-not (Test-Path "$bin\clangd.exe")) {
    Fail "clangd not found at $bin\clangd.exe after install."
    exit 1
}
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (-not $userPath -or ($userPath -split ';' -notcontains $bin)) {
    $newUser = if ($userPath) { "$userPath;$bin" } else { $bin }
    [Environment]::SetEnvironmentVariable('Path', $newUser, 'User')
    Ok "Added $bin to persistent User PATH"
}
$env:PATH = "$env:PATH;$bin"

Write-Host ''
Write-Host '==============================================' -ForegroundColor Green
Write-Host '  clangd installed' -ForegroundColor Green
Write-Host '==============================================' -ForegroundColor Green
& "$bin\clangd.exe" --version | Select-Object -First 1
Write-Host ''
Write-Host 'Open a fresh terminal so PATH propagates, then:' -ForegroundColor Cyan
Write-Host '  python -m graphify.code_intel cpp-index <project>'
Write-Host ''
