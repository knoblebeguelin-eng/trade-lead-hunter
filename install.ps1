<#
.SYNOPSIS
  Install the trade-lead-hunter skill into AI coding agents and set up the stable dashboard launcher.
.EXAMPLE
  .\install.ps1                           # install for all agents (user level)
  .\install.ps1 -Interactive              # guided Chinese wizard (used by 一键安装.bat)
  .\install.ps1 -WithMaps -DesktopShortcut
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
$tlhHome = if ($env:TLH_HOME) { $env:TLH_HOME } else { Join-Path $HOME ".trade-lead-hunter" }

function Test-PythonCandidate([string]$exe, [string[]]$prefixArgs = @()) {
  $prevEap = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    # Metacharacter-free probe (no <, >, |, &, !, single quotes) so .bat/.cmd shims and PS 5.1 never break
    $probe = "import os,sys; ok=sys.version_info[:2] in [(3,m) for m in range(9,40)] and os.path.exists(sys.executable); print('TLH_PY_OK',sys.version_info[0],sys.version_info[1],sys.executable) if ok else None; sys.exit(0 if ok else 1)"
    $out = & $exe @prefixArgs -c $probe 2>$null
    $code = $LASTEXITCODE
    if ($code -eq 0 -and $out) {
      foreach ($rawLine in @($out)) {
        $line = $rawLine.ToString().Trim()
        if ($line -match "^TLH_PY_OK\s+(\d+)\s+(\d+)\s+(.+)$") {
          $ver = "$($Matches[1]).$($Matches[2])"
          $realExe = $Matches[3].Trim()
          if (Test-Path -LiteralPath $realExe) {
            return @{ Exe = $realExe; Version = $ver }
          }
        }
      }
    }
  } catch {} finally {
    $ErrorActionPreference = $prevEap
  }
  return $null
}

function Find-Python {
  if ($env:TLH_PYTHON_ONLY -eq "none") { return $null }
  if ($env:TLH_PYTHON) {
    return (Test-PythonCandidate $env:TLH_PYTHON)
  }
  foreach ($cand in @(
    @{ Exe = "python"; Args = @() },
    @{ Exe = "python3"; Args = @() },
    @{ Exe = "py"; Args = @("-3") }
  )) {
    if (Get-Command $cand.Exe -ErrorAction SilentlyContinue) {
      $found = Test-PythonCandidate $cand.Exe $cand.Args
      if ($found) { return $found }
    }
  }
  # Also scan standard per-user Windows Python installations not yet in current session PATH
  $localPyDir = Join-Path $env:LOCALAPPDATA "Programs\Python"
  if ($localPyDir -and (Test-Path -LiteralPath $localPyDir)) {
    $exes = Get-ChildItem -LiteralPath $localPyDir -Filter "python.exe" -Recurse -ErrorAction SilentlyContinue | Sort-Object FullName -Descending
    foreach ($f in $exes) {
      $found = Test-PythonCandidate $f.FullName
      if ($found) { return $found }
    }
  }
  return $null
}

function Test-MapsComponent([string]$pyExe) {
  if (-not $pyExe) { return "未安装" }
  $prevEap = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    $code = "import os,sys; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); e=p.chromium.executable_path; p.stop(); sys.exit(0 if os.path.exists(e) else 1)"
    & $pyExe -c $code 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) { return "可用" }
  } catch {} finally {
    $ErrorActionPreference = $prevEap
  }
  return "未安装"
}

function Copy-Skill([string]$destRoot) {
  $dest = Join-Path $destRoot $name
  New-Item -ItemType Directory -Force -Path $destRoot | Out-Null
  if (Test-Path -LiteralPath $dest) { Remove-Item -Recurse -Force -LiteralPath $dest }
  Copy-Item -Recurse -Force -LiteralPath $src -Destination $dest
  Get-ChildItem -Recurse -Directory -Filter "__pycache__" -LiteralPath $dest -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force
  Write-Host "  ✓ 技能文件已部署 -> $dest" -ForegroundColor Green
}

function Write-StableLauncher([string]$stableDashboardPy, [string]$pyExe) {
  New-Item -ItemType Directory -Force -Path $tlhHome | Out-Null
  if ($pyExe) {
    [IO.File]::WriteAllText((Join-Path $tlhHome "python_path.txt"), $pyExe, (New-Object System.Text.UTF8Encoding $false))
  }
  $launcherPath = Join-Path $tlhHome "启动客户面板.bat"
  $batLines = @(
    "@echo off",
    "chcp 65001 >nul",
    "title 外贸猎客 · 中文可视化客户管理面板",
    "set `"DASH=$stableDashboardPy`"",
    "if not exist `"%DASH%`" (",
    "  echo [需修复] 找不到已安装的面板程序：%DASH%",
    "  echo 请重新运行外贸猎客目录下的【一键安装.bat】。",
    "  if `"%TLH_NO_PAUSE%`"==`"`" pause",
    "  exit /b 2",
    ")",
    "set `"PY_FILE=%USERPROFILE%\.trade-lead-hunter\python_path.txt`"",
    "if defined TLH_HOME set `"PY_FILE=%TLH_HOME%\python_path.txt`"",
    "set `"SAVED_PY=`"",
    "if exist `"%PY_FILE%`" set /p SAVED_PY=<`"%PY_FILE%`"",
    "set `"FOUND_PY=`"",
    "if defined SAVED_PY call :probe_py `"%SAVED_PY%`"",
    "if not defined FOUND_PY call :probe_py python",
    "if not defined FOUND_PY call :probe_py python3",
    "if not defined FOUND_PY goto :try_py_launcher",
    "call `"%FOUND_PY%`" `"%DASH%`" %*",
    "exit /b %errorlevel%",
    "",
    ":try_py_launcher",
    "call py -3 -c `"import sys; sys.exit(0 if sys.version_info[:2] in [(3,m) for m in range(9,40)] else 1)`" >nul 2>nul",
    "if not %errorlevel%==0 goto :no_python",
    "call py -3 `"%DASH%`" %*",
    "exit /b %errorlevel%",
    "",
    ":no_python",
    "echo [需修复] 未检测到可用的 Python 3.9+，客户面板暂无法启动。",
    "echo 下一步：请从 https://www.python.org/downloads/ 安装 Python 3.9+（勾选 Add Python to PATH），再重新运行【一键安装.bat】。",
    "if `"%TLH_NO_PAUSE%`"==`"`" pause",
    "exit /b 2",
    "",
    ":probe_py",
    "call `"%~1`" -c `"import sys; sys.exit(0 if sys.version_info[:2] in [(3,m) for m in range(9,40)] else 1)`" >nul 2>nul",
    "if %errorlevel%==0 set `"FOUND_PY=%~1`"",
    "exit /b 0"
  )
  $batContent = ($batLines -join "`r`n") + "`r`n"
  [IO.File]::WriteAllText($launcherPath, $batContent, (New-Object System.Text.UTF8Encoding $false))
  return $launcherPath
}

function New-DashboardShortcut([string]$launcherPath) {
  $desk = [Environment]::GetFolderPath("Desktop")
  if (-not $desk -or -not (Test-Path -LiteralPath $desk)) { return }
  $lnkPath = Join-Path $desk "外贸猎客-客户管理面板.lnk"
  $wsh = New-Object -ComObject WScript.Shell
  $sc = $wsh.CreateShortcut($lnkPath)
  $sc.TargetPath = $launcherPath
  $sc.WorkingDirectory = $tlhHome
  $sc.Description = "启动外贸猎客中文可视化客户管理面板（稳定入口）"
  $sc.Save()
  Write-Host "  ✓ 已创建稳定的桌面快捷方式 -> $lnkPath" -ForegroundColor Green
}

if ($Interactive) {
  Write-Host "======================================================" -ForegroundColor Cyan
  Write-Host "   🎯 Trade Lead Hunter · 外贸猎客 一键安装向导" -ForegroundColor Cyan
  Write-Host "======================================================`n" -ForegroundColor Cyan
}

# ---- 1. Copy skill files ----
$skillState = "需修复"
$stableDashboard = Join-Path (Join-Path $PSScriptRoot "skills\trade-lead-hunter\scripts") "dashboard.py"
try {
  if ($Project) {
    Copy-Skill (Join-Path $Project ".agents\skills")
    Copy-Skill (Join-Path $Project ".claude\skills")
    $stableDashboard = Join-Path $Project ".agents\skills\trade-lead-hunter\scripts\dashboard.py"
  } else {
    $targets = [ordered]@{
      "claude"      = Join-Path $HOME ".claude\skills"
      "codex"       = Join-Path $HOME ".codex\skills"
      "antigravity" = Join-Path $HOME ".gemini\config\skills"
      "agents"      = Join-Path $HOME ".agents\skills"
    }
    Write-Host "正在复制 AI 获客技能文件..." -ForegroundColor Cyan
    foreach ($t in $targets.Keys) {
      if ($Target -contains "all" -or $Target -contains $t) {
        Write-Host "[$t]"
        Copy-Skill $targets[$t]
      }
    }
    if (Test-Path -LiteralPath (Join-Path $targets["agents"] "trade-lead-hunter\scripts\dashboard.py")) {
      $stableDashboard = Join-Path $targets["agents"] "trade-lead-hunter\scripts\dashboard.py"
    }
  }
  $skillState = "成功"
} catch {
  Write-Warning "技能文件复制出错：$($_.Exception.Message)"
  $skillState = "需修复"
}

# ---- 2. Check / install Python 3.9+ ----
$py = Find-Python
if (-not $py -and $Interactive -and (Get-Command winget -ErrorAction SilentlyContinue)) {
  $ans = Read-Host "`n未检测到 Python 3.9+。是否现在通过 winget 自动下载安装 Python 3.12？[Y/n]"
  if ($ans -eq "" -or $ans -match "^[Yy]") {
    Write-Host "正在安装 Python 3.12，请稍候..." -ForegroundColor Yellow
    winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
    $py = Find-Python
  }
}

$panelState = if ($py) { "成功（Python $($py.Version): $($py.Exe)）" } else { "需修复（未找到可用的 Python 3.9+）" }

# Write stable launcher in ~/.trade-lead-hunter so moving the unzipped folder never breaks startup
$stableLauncher = $null
if (-not $Project) {
  $stableLauncher = Write-StableLauncher -stableDashboardPy $stableDashboard -pyExe $(if ($py) { $py.Exe } else { "" })
  if ($py) {
    # Initialize unified data_root config if not yet set
    & $py.Exe -c "import sys; sys.path.insert(0, r'$(Split-Path $stableDashboard -Parent)'); import _common; _common.get_data_root()" 2>$null | Out-Null
  }
}

# ---- 3. Optional Google Maps Playwright component ----
$mapsState = if ($py) { Test-MapsComponent $py.Exe } else { "未安装（需先安装 Python 3.9+）" }
$wantMaps = [bool]$WithMaps
if ($Interactive -and -not $wantMaps -and $py -and $mapsState -ne "可用") {
  $m = Read-Host "`n是否安装可选的 Google 地图商家采集组件（Playwright + Chromium，约 140MB）？[y/N]"
  if ($m -match "^[Yy]") { $wantMaps = $true }
}
if ($wantMaps) {
  if (-not $py) {
    $mapsState = "需修复（缺少 Python 3.9+，无法安装 Playwright）"
  } else {
    Write-Host "`n正在安装 Playwright 与 Chromium 浏览器内核..." -ForegroundColor Yellow
    $pipOk = $false
    $prevEap2 = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
      & $py.Exe -m pip install -r (Join-Path $PSScriptRoot "requirements-maps.txt")
      if ($LASTEXITCODE -eq 0) { $pipOk = $true }
    } catch {}
    $browserOk = $false
    if ($pipOk) {
      try {
        & $py.Exe -m playwright install chromium
        if ($LASTEXITCODE -eq 0) { $browserOk = $true }
      } catch {}
    }
    $ErrorActionPreference = $prevEap2
    if ($pipOk -and $browserOk -and ((Test-MapsComponent $py.Exe) -eq "可用")) {
      $mapsState = "可用"
    } else {
      $mapsState = "需修复（地图组件安装失败，不影响客户管理面板与 AI 联网搜客基础功能）"
      Write-Warning $mapsState
    }
  }
}

# ---- 4. Optional Desktop Shortcut (points to stable ~/.trade-lead-hunter launcher) ----
$makeSc = [bool]$DesktopShortcut
if ($Interactive -and -not $makeSc -and $stableLauncher) {
  $s = Read-Host "`n是否在桌面创建“外贸猎客-客户管理面板”快捷方式？[Y/n]"
  if ($s -eq "" -or $s -match "^[Yy]") { $makeSc = $true }
}
if ($makeSc -and $stableLauncher) {
  New-DashboardShortcut $stableLauncher
}

# ---- 5. Honest Component Readiness Summary ----
Write-Host "`n---------------- 组件就绪状态汇总 ----------------" -ForegroundColor Cyan
Write-Host ("  • 技能文件已复制 : " + $skillState) -ForegroundColor $(if ($skillState -eq "成功") { "Green" } else { "Red" })
Write-Host ("  • 客户面板可启动 : " + $panelState) -ForegroundColor $(if ($py) { "Green" } else { "Red" })
Write-Host ("  • 地图组件可用   : " + $mapsState) -ForegroundColor $(if ($mapsState -eq "可用") { "Green" } elseif ($mapsState -match "^需修复") { "Yellow" } else { "Gray" })
Write-Host "--------------------------------------------------" -ForegroundColor Cyan

if ($skillState -ne "成功" -or -not $py) {
  Write-Host "`n⚠️ 安装尚未完全就绪，请按以下下一步完成修复：" -ForegroundColor Yellow
  if (-not $py) {
    Write-Host "  1. 下载并安装 Python 3.9 或更高版本：https://www.python.org/downloads/"
    Write-Host "     （Windows 安装界面底部请务必勾选 'Add Python to PATH'）"
    Write-Host "  2. 安装好 Python 后，重新运行本目录下的【一键安装.bat】或 .\install.ps1。"
  }
  exit 2
}

Write-Host "`n✓ 核心功能已就绪！" -ForegroundColor Green
Write-Host "  • 启动可视化客户管理面板：双击【启动客户面板.bat】（或桌面快捷方式）"
Write-Host "  • 配合 AI 联网搜客与写信：在 Claude Code / Codex / Antigravity 中直接用中文下达获客指令"

if ($Interactive) {
  $openNow = Read-Host "`n是否现在打开中文可视化客户管理面板体验？[y/N]"
  if ($openNow -match "^[Yy]") {
    & $py.Exe $stableDashboard
  }
}
exit 0
