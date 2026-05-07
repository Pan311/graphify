# install-graphify-global.ps1
# Installs Graphify (with the code-intel layer) globally on this machine
# from the LOCAL repo source — so the impact / context / find tools we
# just added are usable everywhere, and any future edits in this repo
# are picked up automatically (editable install).
#
# Wires the skills into Claude Code and Codex, and adds behavioural
# directives so the AI agents actually invoke the tools.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\install-graphify-global.ps1
#   powershell -ExecutionPolicy Bypass -File .\install-graphify-global.ps1 -Force
#
# -Force : reinstall even if 'graphify' is already on PATH.

[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = 'Stop'

function Step($msg)  { Write-Host ''; Write-Host "==> $msg" -ForegroundColor Cyan }
function Ok($msg)    { Write-Host "    [OK]   $msg" -ForegroundColor Green }
function Warn2($msg) { Write-Host "    [WARN] $msg" -ForegroundColor Yellow }
function Skip2($msg) { Write-Host "    [SKIP] $msg" -ForegroundColor DarkGray }
function Fail2($msg) { Write-Host "    [FAIL] $msg" -ForegroundColor Red }

function Test-Cmd($name) {
    return [bool](Get-Command $name -ErrorAction SilentlyContinue)
}

# Repo root = the directory this script is in
$RepoRoot = $PSScriptRoot
if (-not $RepoRoot) { $RepoRoot = (Get-Location).Path }
Write-Host ''
Write-Host "Graphify global installer (editable, from $RepoRoot)" -ForegroundColor Magenta

# ---------- 1. Python ---------------------------------------------------------
Step 'Checking Python (>= 3.10)'
if (-not (Test-Cmd python)) {
    Fail2 'python not on PATH. Install Python 3.10+ first.'
    exit 1
}
$pyVer = (& python -c "import sys; print('%d.%d' % sys.version_info[:2])").Trim()
$parts = $pyVer.Split('.')
if ([int]$parts[0] -lt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -lt 10)) {
    Fail2 "Python $pyVer found, need >= 3.10."
    exit 1
}
Ok "Python $pyVer"

# ---------- 2. Uninstall any existing graphifyy (PyPI version) ---------------
Step 'Removing any prior graphifyy install (clean slate for editable)'
$removed = $false
if (Test-Cmd uv) {
    $tools = & uv tool list 2>$null
    if ($tools -match 'graphifyy') {
        & uv tool uninstall graphifyy 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { Ok 'uv tool uninstall graphifyy'; $removed = $true }
    }
}
if (Test-Cmd pipx) {
    $px = & pipx list --short 2>$null
    if ($px -match 'graphifyy') {
        & pipx uninstall graphifyy 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { Ok 'pipx uninstall graphifyy'; $removed = $true }
    }
}
$pipShow = & python -m pip show graphifyy 2>$null
if ($LASTEXITCODE -eq 0 -and $pipShow) {
    & python -m pip uninstall -y graphifyy | Out-Null
    if ($LASTEXITCODE -eq 0) { Ok 'pip uninstall graphifyy'; $removed = $true }
}
if (-not $removed) { Skip2 'no prior graphifyy install detected' }

# ---------- 3. Editable install from this repo --------------------------------
Step 'Installing graphifyy (editable, from local repo)'
$installed = $false

# uv tool install --editable <path> -- modern uv (recent versions)
if (-not $installed -and (Test-Cmd uv)) {
    Ok 'Trying: uv tool install --editable .'
    & uv tool install --editable $RepoRoot 2>&1 | Tee-Object -Variable uvOut | Out-Null
    if ($LASTEXITCODE -eq 0) { $installed = $true; Ok 'installed via uv tool (editable)' }
    else { Warn2 ("uv tool failed (will try pipx/pip): " + ($uvOut -join ' | ')) }
}

# pipx install -e <path>
if (-not $installed -and (Test-Cmd pipx)) {
    Ok 'Trying: pipx install -e .'
    & pipx install -e $RepoRoot --force 2>&1 | Tee-Object -Variable pxOut | Out-Null
    if ($LASTEXITCODE -eq 0) { $installed = $true; Ok 'installed via pipx (editable)' }
    else { Warn2 ("pipx failed (will fall back to pip --user): " + ($pxOut -join ' | ')) }
}

# pip install --user -e <path>
if (-not $installed) {
    Ok 'Falling back to: python -m pip install --user -e .'
    & python -m pip install --user -e $RepoRoot
    if ($LASTEXITCODE -ne 0) { Fail2 'pip editable install failed.'; exit 1 }
    Ok 'installed via pip --user (editable)'
}

# ---------- 4. Verify graphify on PATH and code_intel importable -------------
Step 'Verifying CLI is on PATH'
if (-not (Test-Cmd graphify)) {
    # pip --user lands the script in %APPDATA%\Python\PyXY\Scripts which is
    # often not on a fresh PowerShell PATH. Auto-fix: add it persistently
    # to User PATH and to the current session.
    $userScripts = (& python -c "import sysconfig; print(sysconfig.get_path('scripts', f'{sysconfig.get_default_scheme()}_user'))").Trim()
    if ($userScripts -and (Test-Path (Join-Path $userScripts 'graphify.exe'))) {
        Warn2 "graphify is installed but not on PATH yet -- found at: $userScripts"
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        if (-not $userPath -or ($userPath -split ';' -notcontains $userScripts)) {
            $newUserPath = if ($userPath) { "$userPath;$userScripts" } else { $userScripts }
            [Environment]::SetEnvironmentVariable('Path', $newUserPath, 'User')
            Ok "Added $userScripts to persistent User PATH"
        }
        if (($env:PATH -split ';') -notcontains $userScripts) {
            $env:PATH = "$env:PATH;$userScripts"
            Ok 'Added to current-session PATH'
        }
        if (-not (Test-Cmd graphify)) {
            Fail2 'still not resolving. Open a new terminal and re-run this script.'
            exit 1
        }
    } else {
        Fail2 'graphify.exe not found anywhere; install must have failed.'
        exit 1
    }
}
$gcmd = Get-Command graphify
Ok "graphify on PATH: $($gcmd.Source)"

Step 'Verifying code_intel module imports'
& python -c "import graphify.code_intel; print('graphify.code_intel OK')"
if ($LASTEXITCODE -ne 0) { Fail2 'graphify.code_intel did not import'; exit 1 }

# ---------- 5. Install IDE skills via graphify CLI ---------------------------
Step 'Installing skills for Claude Code'
& graphify install claude
if ($LASTEXITCODE -ne 0) { Fail2 'graphify install claude failed'; exit 1 }

Step 'Installing skills for Codex'
& graphify install codex
if ($LASTEXITCODE -ne 0) { Fail2 'graphify install codex failed'; exit 1 }

# ---------- 6. Behavioural directives (CLAUDE.md / AGENTS.md) ----------------
$directiveStart = '<!-- graphify-code-intel:start -->'
$directiveEnd   = '<!-- graphify-code-intel:end -->'

$directiveBody = @"
$directiveStart
## graphify code-intel

This machine has graphify installed globally with a code-intel layer for
blast-radius and symbol-context queries. It runs locally — no LLM calls.

**When ``graphify-out/graph.db`` exists in the current project**, prefer these
tools over grep / freeform reading:

- **Before editing or renaming any function/class/method**, run:
  ``python -m graphify.code_intel impact "<symbol>" --direction upstream --max-depth 3``
  Report the callers (with depth and confidence) before making the change.

- **When exploring unfamiliar code**, prefer:
  ``python -m graphify.code_intel context "<symbol>"``
  for the 360-degree view (incoming + outgoing edges grouped by relation).

- **To resolve a partial symbol name**:
  ``python -m graphify.code_intel find "<query>"``

**If ``graphify-out/graph.json`` exists but ``graph.db`` does not**, run once:
  ``python -m graphify.code_intel build .``

**If neither exists**, the project hasn't been indexed yet. Either run
``/graphify .`` (skill flow) or skip these tools.

These calls take milliseconds and cost nothing.
$directiveEnd
"@

function Install-Directive {
    param([string]$file, [string]$label)
    $dir = Split-Path -Parent $file
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }

    $existing = if (Test-Path -LiteralPath $file) { Get-Content -Raw -LiteralPath $file } else { '' }
    $hasBlock = $existing.Contains($directiveStart) -and $existing.Contains($directiveEnd)

    if ($hasBlock) {
        # Replace just the block, keep everything else verbatim
        $beforeIdx = $existing.IndexOf($directiveStart)
        $afterIdx  = $existing.IndexOf($directiveEnd) + $directiveEnd.Length
        $before    = $existing.Substring(0, $beforeIdx).TrimEnd()
        $after     = $existing.Substring($afterIdx)
        $rebuilt   = if ($before) { "$before`r`n`r`n$directiveBody$after" } else { "$directiveBody$after" }
        Set-Content -LiteralPath $file -Value $rebuilt -Encoding UTF8 -NoNewline
        Ok "$label : updated graphify-code-intel block in $file"
    } else {
        $new = if ($existing) { $existing.TrimEnd() + "`r`n`r`n" + $directiveBody + "`r`n" } else { $directiveBody + "`r`n" }
        Set-Content -LiteralPath $file -Value $new -Encoding UTF8 -NoNewline
        Ok "$label : added graphify-code-intel block to $file"
    }
}

Step 'Adding code-intel directives to AI agent instructions'

$claudeMd = Join-Path $HOME '.claude\CLAUDE.md'
Install-Directive -file $claudeMd -label 'Claude Code'

$codexAgents = Join-Path $HOME '.codex\AGENTS.md'
Install-Directive -file $codexAgents -label 'Codex'

# ---------- 7. Done ----------------------------------------------------------
Write-Host ''
Write-Host '==============================================' -ForegroundColor Green
Write-Host '  Graphify (with code-intel) installed' -ForegroundColor Green
Write-Host '==============================================' -ForegroundColor Green
Write-Host ''
Write-Host 'Editable install: edits to' -ForegroundColor Cyan
Write-Host "  $RepoRoot"
Write-Host 'are picked up automatically -- no reinstall needed.' -ForegroundColor Cyan
Write-Host ''
Write-Host 'Per-project setup (run once in each repo you want to query):' -ForegroundColor Cyan
Write-Host '  graphify extract . --backend ollama       # or claude/kimi'
Write-Host '  python -m graphify.code_intel build .     # compile SQLite layer'
Write-Host ''
Write-Host 'Then in Claude Code or Codex:' -ForegroundColor Cyan
Write-Host '  Ask: "what depends on validate_user?"'
Write-Host '  The agent will run impact() and report the blast radius.'
Write-Host ''
Write-Host 'Direct CLI invocation (works without the IDE):' -ForegroundColor Cyan
Write-Host '  python -m graphify.code_intel impact "<symbol>" --direction upstream'
Write-Host '  python -m graphify.code_intel context "<symbol>"'
Write-Host '  python -m graphify.code_intel find "<query>"'
Write-Host ''
