<#
.SYNOPSIS
    bc-game-kit 课堂工程 G5 一键检查。

.DESCRIPTION
    跑一次 Godot 验证工程，解析 [verify] 日志，产出机器可读报告并给出退出码。
    供 CI / 发布前人工复核共用：退出码 0 通过，1 失败，2 环境不满足。

    它检查的是计划书 §7.1 的 G5 项：lesson.json 合法性、资源存在性、
    .ogv 可解码、时间轴单调、禁止 URL、SubViewport 2 倍且视频铺满、
    finished 时长与契约相符、结束可重播、字幕与契约逐字一致。

.PARAMETER Godot
    Godot 可执行文件。必须用 console 版，普通版拿不到 stdout。

.PARAMETER Project
    Godot 工程目录（含 project.godot）。

.PARAMETER Shots
    截图输出目录。

.EXAMPLE
    .\check_g5.ps1
    .\check_g5.ps1 -Godot "D:\tools\godot\Godot_v4.8-stable_win64_console.exe"
#>
[CmdletBinding()]
param(
    [string]$Godot = 'C:\Users\hunte\Tools\godot-4.8\bin\Godot_v4.8-stable_win64_console.exe',
    [string]$Project = $PSScriptRoot,
    [string]$Shots = (Join-Path (Split-Path $PSScriptRoot -Parent) 'preview'),
    [int]$TimeoutSec = 120
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $Godot)) {
    Write-Host "[G5] 找不到 Godot：$Godot" -ForegroundColor Red
    Write-Host "[G5] 用 -Godot 指定 Godot_v4.x-stable_win64_console.exe 的绝对路径。" -ForegroundColor Yellow
    exit 2
}
if (-not (Test-Path -LiteralPath (Join-Path $Project 'project.godot'))) {
    Write-Host "[G5] 不是 Godot 工程目录：$Project" -ForegroundColor Red
    exit 2
}

$logPath = Join-Path $Project '_g5.log'
$errPath = Join-Path $Project '_g5.log.err'
Remove-Item -LiteralPath $logPath, $errPath -Force -ErrorAction SilentlyContinue

# 导入步骤是必需的：新克隆的仓库里 .godot/ 缓存不存在，
# 直接跑主场景会因为资源未导入而失败，这种失败很容易被误判成代码问题。
Write-Host "[G5] 导入资源…" -ForegroundColor Cyan
$import = Start-Process -FilePath $Godot `
    -ArgumentList @('--headless', '--path', $Project, '--import') `
    -NoNewWindow -Wait -PassThru `
    -RedirectStandardOutput (Join-Path $Project '_g5_import.log') `
    -RedirectStandardError (Join-Path $Project '_g5_import.log.err')
if ($import.ExitCode -ne 0) {
    Write-Host "[G5] 导入失败（退出码 $($import.ExitCode)），详见 _g5_import.log" -ForegroundColor Red
    exit 1
}

Write-Host "[G5] 运行验证场景…" -ForegroundColor Cyan
$run = Start-Process -FilePath $Godot `
    -ArgumentList @('--path', $Project, '--', "--shots=$Shots") `
    -PassThru -WindowStyle Minimized `
    -RedirectStandardOutput $logPath -RedirectStandardError $errPath

if (-not $run.WaitForExit($TimeoutSec * 1000)) {
    # 超时通常意味着脚本抛异常后场景没退出（曾经的 get_length 事故就是这样），
    # 必须强杀，否则残留进程会占着显卡与音频设备。
    try { $run.Kill($true) } catch { }
    Write-Host "[G5] 超时（${TimeoutSec}s）已终止。多半是脚本异常导致场景没退出。" -ForegroundColor Red
    Get-Content -LiteralPath $errPath -ErrorAction SilentlyContinue | Select-Object -Last 20 | ForEach-Object { "  $_" }
    exit 1
}

$lines = @()
if (Test-Path -LiteralPath $logPath) {
    $lines = Get-Content -LiteralPath $logPath -Encoding utf8
}

# 逐项判定：验证脚本以 "结论" 段落输出 "<名>：true/false"，这里只认这几行。
$checks = @()
foreach ($line in $lines) {
    if ($line -match '^\[verify\]\s+(?<name>[^：]+)：(?<val>true|false)') {
        $checks += [pscustomobject]@{
            项目 = $Matches['name'].Trim()
            结果 = $Matches['val']
            通过 = ($Matches['val'] -eq 'true')
        }
    }
}

$errLines = @()
if (Test-Path -LiteralPath $errPath) {
    $errLines = Get-Content -LiteralPath $errPath -Encoding utf8 |
        Where-Object { $_ -match 'ERROR|SCRIPT ERROR|Parse Error' }
}

$done = $lines -contains '[verify] DONE'
$failed = @($checks | Where-Object { -not $_.通过 })
$passed = ($checks.Count -gt 0) -and ($failed.Count -eq 0) -and $done -and ($errLines.Count -eq 0) -and ($run.ExitCode -eq 0)

$report = @()
$report += "BoardCraft G5 课堂工程检查"
$report += "时间：$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
$report += "工程：$Project"
$report += "Godot：$Godot"
$report += "退出码：$($run.ExitCode)"
$report += "-------"
$report += ($checks | ForEach-Object { "{0,-16} {1}" -f $_.项目, $_.结果 })
$report += "-------"
$report += "结论：$(if ($passed) { 'PASS' } else { 'FAIL' })"
if ($errLines.Count -gt 0) {
    $report += "引擎错误："
    $report += $errLines
}
$reportPath = Join-Path $Shots 'g5_report.txt'
New-Item -ItemType Directory -Force -Path $Shots | Out-Null
$report | Set-Content -LiteralPath $reportPath -Encoding utf8

$checks | Format-Table -AutoSize | Out-String | Write-Host
if ($errLines.Count -gt 0) {
    Write-Host "[G5] 引擎报错 $($errLines.Count) 条：" -ForegroundColor Red
    $errLines | Select-Object -First 10 | ForEach-Object { Write-Host "  $_" }
}
Write-Host "[G5] 报告：$reportPath"

if ($passed) {
    Write-Host "[G5] PASS" -ForegroundColor Green
    exit 0
}
Write-Host "[G5] FAIL" -ForegroundColor Red
exit 1