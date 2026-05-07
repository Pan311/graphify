# setup-clangd.ps1
# Installs LLVM (which includes clangd.exe) on Windows. Required before
# Phase 2 / `python -m graphify.code_intel cpp-index` will work.
#
# Tries: winget -> direct GitHub release download.
# Discovers clangd dynamically after install -- no hardcoded install paths.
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

# ----------------------------------------------------------------------------
# Dynamic PATH refresh: read User + Machine PATH from the registry, merge,
# overwrite the current session's $env:PATH. Lets us see PATH changes a
# winget install made *during* this script run, without restarting the shell.
# ----------------------------------------------------------------------------
function Update-PathFromRegistry {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user    = [Environment]::GetEnvironmentVariable('Path', 'User')
    $parts = New-Object System.Collections.ArrayList
    foreach ($src in @($machine, $user)) {
        if (-not $src) { continue }
        foreach ($p in ($src -split ';')) {
            if ($p -and ($parts -notcontains $p)) { [void]$parts.Add($p) }
        }
    }
    $env:PATH = $parts -join ';'
}

# ----------------------------------------------------------------------------
# Find clangd anywhere we can: refreshed PATH first, then registry-tracked
# install dirs (winget LLVM, MSI LLVM uninstall entries).
# ----------------------------------------------------------------------------
function Find-Clangd {
    Update-PathFromRegistry
    $cmd = Get-Command clangd -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }

    # Probe Windows registry for any LLVM install -- works for LLVM MSI installs
    # and winget (which uses MSI under the hood for LLVM.LLVM).
    $regPaths = @(
        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall',
        'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'
    )
    foreach ($rp in $regPaths) {
        if (-not (Test-Path $rp)) { continue }
        Get-ChildItem $rp -ErrorAction SilentlyContinue | ForEach-Object {
            try {
                $props = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue
                $name = $props.DisplayName
                if ($name -and $name -like '*LLVM*') {
                    $loc = $props.InstallLocation
                    if ($loc) {
                        $candidate = Join-Path $loc 'bin\clangd.exe'
                        if (Test-Path -LiteralPath $candidate) { return $candidate }
                    }
                }
            } catch { }
        }
    }
    return $null
}

# ----------------------------------------------------------------------------
# Persist a discovered clangd dir into User PATH (idempotent), and into the
# current session.
# ----------------------------------------------------------------------------
function Add-DirToUserPath {
    param([string]$dir)
    if (-not $dir) { return }
    if (-not (Test-Path -LiteralPath $dir)) { return }
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if (-not $userPath -or ($userPath -split ';' -notcontains $dir)) {
        $newUser = if ($userPath) { "$userPath;$dir" } else { $dir }
        [Environment]::SetEnvironmentVariable('Path', $newUser, 'User')
        Ok "Added $dir to persistent User PATH"
    }
    if (($env:PATH -split ';') -notcontains $dir) {
        $env:PATH = "$env:PATH;$dir"
        Ok "Added $dir to current-session PATH"
    }
}

Write-Host ''
Write-Host 'clangd setup (Phase 2 prerequisite)' -ForegroundColor Magenta

# ---------- 1. Already installed? --------------------------------------------
Step 'Checking for existing clangd'
$found = Find-Clangd
if ($found) {
    $bin = Split-Path -Parent $found
    Add-DirToUserPath -dir $bin
    Ok "clangd available: $found"
    & $found --version | Select-Object -First 1
    exit 0
}

# ---------- 2. Try winget ----------------------------------------------------
if (Get-Command winget -ErrorAction SilentlyContinue) {
    Step 'Installing LLVM via winget'
    & winget install --silent --exact --id LLVM.LLVM --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE -eq 0) {
        Ok 'winget install completed'
        $found = Find-Clangd
        if ($found) {
            Add-DirToUserPath -dir (Split-Path -Parent $found)
            & $found --version | Select-Object -First 1
            Write-Host ''
            Write-Host 'Done. Open a fresh terminal so PATH propagates everywhere.' -ForegroundColor Green
            exit 0
        }
        Warn 'winget reported success but clangd was not located afterwards. Falling through to direct download.'
    } else {
        Warn "winget exit code $LASTEXITCODE -- falling through to direct download."
    }
} else {
    Warn 'winget not available -- falling through to direct download.'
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

# Re-discover dynamically (no hardcoded install dir).
$found = Find-Clangd
if (-not $found) {
    Fail 'clangd was installed but could not be located via PATH or registry.'
    Fail 'Verify with `where.exe clangd` after restarting your terminal.'
    exit 1
}
Add-DirToUserPath -dir (Split-Path -Parent $found)

Write-Host ''
Write-Host '==============================================' -ForegroundColor Green
Write-Host '  clangd installed' -ForegroundColor Green
Write-Host '==============================================' -ForegroundColor Green
& $found --version | Select-Object -First 1
Write-Host ''
Write-Host 'Open a fresh terminal so PATH propagates, then:' -ForegroundColor Cyan
Write-Host '  python -m graphify.code_intel cpp-index <project>'
Write-Host ''
