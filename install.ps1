<#
.SYNOPSIS
  Install the trade-lead-hunter skill into AI coding agents.
.EXAMPLE
  .\install.ps1                      # install for all detected agents (user level)
  .\install.ps1 -Target claude       # only Claude Code
  .\install.ps1 -Project D:\Work\x   # project level: <x>\.agents\skills and <x>\.claude\skills
#>
param(
  [ValidateSet("all", "claude", "codex", "antigravity")]
  [string[]]$Target = @("all"),
  [string]$Project = ""
)
$ErrorActionPreference = "Stop"
$src = Join-Path $PSScriptRoot "skills\trade-lead-hunter"
$name = "trade-lead-hunter"

function Copy-Skill([string]$destRoot) {
  $dest = Join-Path $destRoot $name
  New-Item -ItemType Directory -Force -Path $destRoot | Out-Null
  if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
  Copy-Item -Recurse -Force $src $dest
  Get-ChildItem -Recurse -Directory -Filter "__pycache__" $dest | Remove-Item -Recurse -Force
  Write-Host "  installed -> $dest" -ForegroundColor Green
}

if ($Project) {
  Copy-Skill (Join-Path $Project ".agents\skills")
  Copy-Skill (Join-Path $Project ".claude\skills")
} else {
  $targets = @{
    "claude"      = Join-Path $HOME ".claude\skills"
    "codex"       = Join-Path $HOME ".codex\skills"
    "antigravity" = Join-Path $HOME ".gemini\config\skills"
  }
  foreach ($t in $targets.Keys) {
    if ($Target -contains "all" -or $Target -contains $t) {
      Write-Host "[$t]"
      Copy-Skill $targets[$t]
    }
  }
}

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
  Write-Warning "Python 3.9+ not found in PATH. Install it from https://www.python.org/downloads/"
}
Write-Host "`nDone. Restart your agent, then ask e.g.: '帮我找德国的 LED 灯具进口商并写开发信'"
Write-Host "Optional Google Maps source: pip install playwright; python -m playwright install chromium"
