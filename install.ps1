<#
.SYNOPSIS
  Install the trade-lead-hunter skill into AI coding agents (with optional interactive wizard).
.EXAMPLE
  .\install.ps1                           # install for all agents (user level)
  .\install.ps1 -Interactive              # guided Chinese wizard (used by 一键安装.bat)
  .\install.ps1 -WithMaps -DesktopShortcut
  .\install.ps1 -Target claude            # only Claude Code
  .\install.ps1 -Project D:\Work\x        # project level: <x>\.agents\skills and <x>\.claude\skills
#>
param(
  [ValidateSet("all", "claude", "codex", "antigravity", "agents")]
  [string[]]$Target = @("all"),
  [string]$Project = "",
  [switch]$WithMaps,
  [switch]$DesktopShortcut,
  [switch]$Interactive
)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$src = Join-Path $PSScriptRoot "skills\trade-lead-hunter"
$name = "trade-lead-hunter"

function Find-Python {
  foreach ($cmd in @("python", "python3", "py")) {
    $c = Get-Command $cmd -ErrorAction SilentlyContinue
    if (-not $c) { continue }
    try {
      $ver = & $cmd -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}' if sys.version_info>=(3,9) else '')" 2>$null
      if ($ver) { return @{ Cmd = $cmd; Version = $ver.Trim() } }
    } catch {}
  }
  return $null
}

function Copy-Skill([string]$destRoot) {
  $dest = Join-Path $destRoot $name
  New-Item -ItemType Directory -Force -Path $destRoot | Out-Null
  if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
  Copy-Item -Recurse -Force $src $dest
  Get-ChildItem -Recurse -Directory -Filter "__pycache__" $dest -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force
  Write-Host "  ✓ 已安装 -> $dest" -ForegroundColor Green
}

function New-DashboardShortcut {
  $bat = Join-Path $PSScriptRoot "启动客户面板.bat"
  $desk = [Environment]::GetFolderPath("Desktop")
  if (-not $desk -or -not (Test-Path $desk)) { return }
  $lnkPath = Join-Path $desk "外贸猎客-客户管理面板.lnk"
  $wsh = New-Object -ComObject WScript.Shell
  $sc = $wsh.CreateShortcut($lnkPath)
  $sc.TargetPath = $bat
  $sc.WorkingDirectory = $PSScriptRoot
  $sc.Description = "启动外贸猎客中文可视化客户管理面板"
  $sc.Save()
  Write-Host "  ✓ 已创建桌面快捷方式 -> $lnkPath" -ForegroundColor Green
}

if ($Interactive) {
  Write-Host "======================================================" -ForegroundColor Cyan
  Write-Host "   🎯 Trade Lead Hunter · 外贸猎客 一键安装向导" -ForegroundColor Cyan
  Write-Host "======================================================`n" -ForegroundColor Cyan
}

# 1. Check Python 3.9+
$py = Find-Python
if (-not $py) {
  Write-Warning "未检测到 Python 3.9 或更高版本。"
  if ($Interactive -and (Get-Command winget -ErrorAction SilentlyContinue)) {
    $ans = Read-Host "是否现在自动为您下载并安装 Python 3.12？[Y/n]"
    if ($ans -eq "" -or $ans -match "^[Yy]") {
      Write-Host "正在通过系统 winget 安装 Python 3.12，请稍候..." -ForegroundColor Yellow
      winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
      $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
      $py = Find-Python
    }
  }
  if (-not $py) {
    Write-Warning "请先安装 Python 3.10+（安装时勾选 Add Python to PATH）：https://www.python.org/downloads/"
  }
} else {
  Write-Host "✓ 检测到 Python $($py.Version) ($($py.Cmd))" -ForegroundColor Green
}

# 2. Copy skill files
if ($Project) {
  Copy-Skill (Join-Path $Project ".agents\skills")
  Copy-Skill (Join-Path $Project ".claude\skills")
} else {
  $targets = [ordered]@{
    "claude"      = Join-Path $HOME ".claude\skills"
    "codex"       = Join-Path $HOME ".codex\skills"
    "antigravity" = Join-Path $HOME ".gemini\config\skills"
    "agents"      = Join-Path $HOME ".agents\skills"
  }
  Write-Host "`n正在部署 AI 获客技能包..." -ForegroundColor Cyan
  foreach ($t in $targets.Keys) {
    if ($Target -contains "all" -or $Target -contains $t) {
      Write-Host "[$t]"
      Copy-Skill $targets[$t]
    }
  }
}

# 3. Optional Google Maps Playwright dependency
$installMaps = [bool]$WithMaps
if ($Interactive -and -not $installMaps -and $py) {
  $m = Read-Host "`n是否顺便安装 Google 地图商家采集组件（Playwright + Chromium，约 140MB）？[y/N]"
  if ($m -match "^[Yy]") { $installMaps = $true }
}
if ($installMaps -and $py) {
  Write-Host "正在安装 Playwright 与 Chromium 浏览器内核..." -ForegroundColor Yellow
  & $py.Cmd -m pip install -r (Join-Path $PSScriptRoot "requirements-maps.txt")
  & $py.Cmd -m playwright install chromium
  Write-Host "  ✓ Google 地图采集组件安装完成" -ForegroundColor Green
}

# 4. Optional Desktop Shortcut
$makeSc = [bool]$DesktopShortcut
if ($Interactive -and -not $makeSc) {
  $s = Read-Host "`n是否在桌面创建“外贸猎客-客户管理面板”快捷方式？[Y/n]"
  if ($s -eq "" -or $s -match "^[Yy]") { $makeSc = $true }
}
if ($makeSc) {
  New-DashboardShortcut
}

Write-Host "`n🎉 安装全部完成！" -ForegroundColor Green
Write-Host "  • 在 Claude Code / Codex / Antigravity 中直接说：'帮我开一个获客项目：找德国的 LED 灯具批发商'"
Write-Host "  • 双击【启动客户面板.bat】即可在浏览器打开中文可视化客户管理系统"

if ($Interactive -and $py) {
  $openNow = Read-Host "`n是否现在打开中文可视化客户管理面板体验？[y/N]"
  if ($openNow -match "^[Yy]") {
    $leadsDir = Join-Path $PSScriptRoot "trade-leads"
    New-Item -ItemType Directory -Force -Path $leadsDir | Out-Null
    & $py.Cmd (Join-Path $PSScriptRoot "skills\trade-lead-hunter\scripts\dashboard.py") --root $leadsDir
  }
}
