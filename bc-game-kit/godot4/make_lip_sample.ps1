<#
.SYNOPSIS
    渲染口型样片：逐帧出图 → ffmpeg 合成带旁白的 MP4。

.DESCRIPTION
    产出 `preview/lip_sample.mp4`（v1 基线）或 `preview/lip_sample_v2.mp4`（v2 连续过渡），
    用于人耳人眼验收"读这个音时嘴形对不对"。机器只能证明形态键被驱动、
    时间对得上（见 tools/eval_lip_alignment.py），形状对不对必须看片子。

    v1 与 v2 的差别在 RenderLipSample.gd 的 `_version`：
      v1 = 口型硬切、头不动、单灯（复现基线用）
      v2 = 交叠淡入淡出 + 包络驱动 head 微动 + 三灯 ACES（默认首选）

    Godot 必须是 console 版：普通版拿不到 stdout，失败时只剩黑屏。

.PARAMETER Version
    样片版本：v1（24 fps 硬切）或 v2（30 fps 连续）。默认 v2。

.PARAMETER Frames
    中间帧目录。默认 preview/lipframes，已在 .gitignore 中，可随时删除。

.EXAMPLE
    .\make_lip_sample.ps1
    .\make_lip_sample.ps1 -Version v1 -Out ..\preview\lip_sample.mp4
#>
[CmdletBinding()]
param(
    [string]$Godot = 'C:\Users\hunte\Tools\godot-4.8\bin\Godot_v4.8-stable_win64_console.exe',
    [string]$Project = $PSScriptRoot,
    [ValidateSet('v1', 'v2')]
    [string]$Version = 'v2',
    [string]$Frames = (Join-Path (Split-Path $PSScriptRoot -Parent) 'preview\lipframes'),
    [string]$Out = '',
    # 帧率必须与版本匹配：v1 基线是 24 fps，v2 是 30 fps；显式传 -Fps 可覆盖（用于对照实验）
    [int]$Fps = 0
)

$ErrorActionPreference = 'Stop'

# 版本默认值：只有没显式传参时才套用，避免"v2 出片却是 24 fps"这类静默不一致
if (-not $Out) {
    $name = if ($Version -eq 'v1') { 'lip_sample.mp4' } else { 'lip_sample_v2.mp4' }
    $Out = Join-Path (Split-Path $PSScriptRoot -Parent) "preview\$name"
}
if ($Fps -le 0) { $Fps = if ($Version -eq 'v1') { 24 } else { 30 } }

if (-not (Test-Path -LiteralPath $Godot)) {
    Write-Host "[sample] 找不到 Godot：$Godot" -ForegroundColor Red
    exit 2
}

# v2 依赖语音包络：旁白换过就必须重新生成，否则头动的是旧语音的节奏
if ($Version -eq 'v2') {
    $env = Join-Path $Project 'assets\voice_envelope.json'
    $wav = Join-Path $Project 'assets\narration_5s.wav'
    $wavTime = (Get-Item -LiteralPath $wav).LastWriteTime
    $envTime = if (Test-Path -LiteralPath $env) { (Get-Item -LiteralPath $env).LastWriteTime } else { [datetime]::MinValue }
    if ($envTime -lt $wavTime) {
        Write-Host "[sample] 包络比旁白旧，重新生成…" -ForegroundColor Yellow
        & python (Join-Path (Split-Path $PSScriptRoot -Parent) 'tools\make_voice_envelope.py') --audio $wav --output $env
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[sample] 包络生成失败" -ForegroundColor Red
            exit 1
        }
    }
}

New-Item -ItemType Directory -Force -Path $Frames | Out-Null
Get-ChildItem -LiteralPath $Frames -Filter *.png -ErrorAction SilentlyContinue | Remove-Item -Force

Write-Host "[sample] 渲染帧序列（$Version / $Fps fps）…" -ForegroundColor Cyan
$run = Start-Process -FilePath $Godot `
    -ArgumentList @('--path', $Project, 'res://lip_sample.tscn', '--', "--frames=$Frames", "--fps=$Fps", "--version=$Version") `
    -NoNewWindow -Wait -PassThru `
    -RedirectStandardOutput (Join-Path $Project '_lipsample.log') `
    -RedirectStandardError (Join-Path $Project '_lipsample.log.err')
if ($run.ExitCode -ne 0) {
    Write-Host "[sample] 渲染失败（退出码 $($run.ExitCode)），见 _lipsample.log" -ForegroundColor Red
    exit 1
}

$count = (Get-ChildItem -LiteralPath $Frames -Filter *.png).Count
Write-Host "[sample] 已出图 $count 帧" -ForegroundColor Cyan
if ($count -lt 2) {
    Write-Host "[sample] 帧数不足，放弃合成" -ForegroundColor Red
    exit 1
}

Write-Host "[sample] 合成 MP4…" -ForegroundColor Cyan
# 旁白用未压缩的 wav：帧表就是对着它生成的，换 ogg 会带进重采样延迟
& ffmpeg -y -loglevel error -framerate $Fps -i (Join-Path $Frames 'f_%04d.png') `
    -i (Join-Path $Project 'assets\narration_5s.wav') `
    -c:v libx264 -crf 20 -pix_fmt yuv420p -c:a aac -b:a 128k -shortest $Out
if ($LASTEXITCODE -ne 0) {
    Write-Host "[sample] ffmpeg 失败" -ForegroundColor Red
    exit 1
}

Write-Host "[sample] 完成：$Out" -ForegroundColor Green
exit 0