# install-graphify.ps1
# One-click installer: gets graphify on your machine and registers the skill
# for both Claude Code and Codex.
#
# Run from PowerShell:
#     powershell -ExecutionPolicy Bypass -File .\install-graphify.ps1
# Or double-click the .bat wrapper.

$ErrorActionPreference = 'Stop'

function Write-Step($msg)  { Write-Host "==> $msg" -ForegroundColor Cyan }
function Write-Ok($msg)    { Write-Host "    $msg" -ForegroundColor Green }
function Write-Warn2($msg) { Write-Host "    $msg" -ForegroundColor Yellow }
function Write-Err($msg)   { Write-Host "    $msg" -ForegroundColor Red }

function Test-Cmd($name) {
    return [bool](Get-Command $name -ErrorAction SilentlyContinue)
}

# ---------- 1. Python ---------------------------------------------------------
Write-Step 'Checking Python (>= 3.10)'
if (-not (Test-Cmd python)) {
    Write-Err 'python not found on PATH. Install Python 3.10+ from https://www.python.org/downloads/ and re-run.'
    exit 1
}
$pyVer = (& python -c "import sys; print('%d.%d' % sys.version_info[:2])").Trim()
$parts = $pyVer.Split('.')
$pyMajor = [int]$parts[0]
$pyMinor = [int]$parts[1]
if ($pyMajor -lt 3 -or ($pyMajor -eq 3 -and $pyMinor -lt 10)) {
    Write-Err "Python $pyVer found, but graphify needs >= 3.10."
    exit 1
}
Write-Ok "Python $pyVer OK"

# ---------- 2. Install / upgrade graphifyy -----------------------------------
Write-Step 'Installing graphifyy (PyPI package that provides the graphify CLI)'

$installed = $false
if (Test-Cmd uv) {
    Write-Ok 'uv detected -> uv tool install graphifyy'
    & uv tool install --upgrade graphifyy
    if ($LASTEXITCODE -eq 0) { $installed = $true }
}
if (-not $installed -and (Test-Cmd pipx)) {
    Write-Ok 'pipx detected -> pipx install graphifyy'
    & pipx install --force graphifyy
    if ($LASTEXITCODE -eq 0) { $installed = $true }
}
if (-not $installed) {
    Write-Ok 'Falling back to: python -m pip install --user --upgrade graphifyy'
    & python -m pip install --user --upgrade graphifyy
    if ($LASTEXITCODE -ne 0) {
        Write-Err 'pip install failed.'
        exit 1
    }
    $installed = $true
}

# ---------- 3. Locate the graphify binary ------------------------------------
Write-Step 'Locating graphify on PATH'
if (-not (Test-Cmd graphify)) {
    $userScripts = & python -c "import sysconfig; print(sysconfig.get_path('scripts', f'{sysconfig.get_default_scheme()}_user'))" 2>$null
    if ($userScripts -and (Test-Path (Join-Path $userScripts 'graphify.exe'))) {
        Write-Warn2 "graphify is installed but not on PATH. Found at: $userScripts"
        Write-Warn2 'Add it to your PATH, then re-run this script. (Or open a new terminal - uv/pipx usually add their bin dirs automatically.)'
        exit 1
    }
    Write-Err 'graphify not on PATH after install. Open a new terminal and re-run this script.'
    exit 1
}
$graphifyVer = (& graphify --version 2>&1 | Select-Object -First 1)
Write-Ok "graphify found: $graphifyVer"

# ---------- 4. Heads-up about CLAUDE.md --------------------------------------
$claudeMd = Join-Path $HOME '.claude\CLAUDE.md'
if (Test-Path $claudeMd) {
    Write-Warn2 "Note: 'graphify install claude' will append a '## graphify' section to $claudeMd if not already present."
}

# ---------- 5. Install the skills --------------------------------------------
Write-Step 'Installing Claude Code skill'
& graphify install claude
if ($LASTEXITCODE -ne 0) { Write-Err 'claude install returned non-zero'; exit 1 }

Write-Step 'Installing Codex skill'
& graphify install codex
if ($LASTEXITCODE -ne 0) { Write-Err 'codex install returned non-zero'; exit 1 }

# ---------- 6. Done ----------------------------------------------------------
Write-Host ''
Write-Host '==============================================' -ForegroundColor Green
Write-Host '  Graphify installed for Claude Code + Codex' -ForegroundColor Green
Write-Host '==============================================' -ForegroundColor Green
Write-Host ''
Write-Host 'Next steps:' -ForegroundColor Cyan
Write-Host '  1. Open Claude Code or Codex in any project folder'
Write-Host '  2. Type:  /graphify .'
Write-Host ''
Write-Host 'For headless use without an IDE:' -ForegroundColor Cyan
Write-Host '  $env:ANTHROPIC_API_KEY = "<key>"   # or MOONSHOT_API_KEY, or run Ollama'
Write-Host '  graphify extract . --backend claude'
Write-Host ''
Write-Host 'Privacy reminder:' -ForegroundColor Yellow
Write-Host '  Code files stay local (tree-sitter AST).'
Write-Host '  Docs/PDFs/images go to whichever LLM you point graphify at.'
Write-Host '  Use --backend ollama for fully-local runs.'
Write-Host ''
