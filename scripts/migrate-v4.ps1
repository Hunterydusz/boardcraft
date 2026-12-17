# migrate-v4.ps1 — 把生产线独立仓 BoardCraft-V4 并入 BoardCraft.Agent（`production/` 子目录）
#
# 默认 dry-run：只打印计划与实测前置条件，不动任何文件。
# 真执行：pwsh -File scripts\migrate-v4.ps1 -Execute
#
# 依据：BC-DEC-ORC-004（生产线并入单仓）
# 设计约束：
#   1. 用 git subtree 保留 V4 的 23 条提交历史，不做「删了重贴」的丢史搬迁。
#   2. 只搬 git 跟踪的 236 个文件（1.6 MB）；13 GB 产物（tts/manim/exports/parsed/cards/wiki/boards/raw 大二进制）
#      本来就在 V4 .gitignore 里，用 Move-Item 平移到 production/ 下，不进版本库。
#   3. 旧仓目录不删除，改名为 BoardCraft-V4.merged-<date> 留作回退，确认稳定后再人工清理。
param(
    [switch]$Execute,
    [string]$V4 = 'E:\Workshop\BoardCraft-V4',
    [string]$Agent = 'E:\Workshop\BoardCraft.Agent',
    [string]$Prefix = 'production'
)

$ErrorActionPreference = 'Stop'
$mode = if ($Execute) { 'EXECUTE' } else { 'DRY-RUN' }

function Step([string]$n, [string]$msg) { Write-Host "`n[$n] $msg" -ForegroundColor Cyan }
function Info([string]$msg) { Write-Host "     $msg" -ForegroundColor DarkGray }
function Act([string]$msg) { Write-Host "  -> $msg" -ForegroundColor Yellow }

Write-Host "=== migrate-v4 ($mode) ===" -ForegroundColor Green
Info "V4    : $V4"
Info "Agent : $Agent"
Info "Prefix: $Prefix/"

# ---------- 0. 前置检查 ----------
Step '0' '前置条件'
if (-not (Test-Path -LiteralPath $V4)) { throw "V4 仓不存在：$V4" }
if (-not (Test-Path -LiteralPath (Join-Path $Agent '.git'))) { throw "Agent 不是 git 仓：$Agent" }
if (Test-Path -LiteralPath (Join-Path $Agent $Prefix)) { throw "目标目录已存在，拒绝覆盖：$Agent\$Prefix" }

Push-Location $Agent
try {
    # 只卡「已跟踪文件的改动」：未跟踪文件（如本脚本自己）不会破坏 subtree add
    $agentDirty = git status --porcelain --untracked-files=no
    if ($agentDirty) { throw "Agent 有未提交的已跟踪改动，先提交：`n$($agentDirty -join "`n")" }
    Info 'Agent 工作树干净'

    if (git remote | Select-String -SimpleMatch 'v4-local') {
        Info 'remote v4-local 已存在'
    } else {
        Act "git remote add v4-local $V4"
        if ($Execute) { git remote add v4-local $V4 }
    }
} finally { Pop-Location }

Push-Location $V4
try {
    $v4Dirty = git status --porcelain
    if ($v4Dirty) { throw "V4 工作树不干净，先提交：`n$($v4Dirty -join "`n")" }
    $tracked = @(git ls-files)
    $sizeMB = [math]::Round((($tracked | ForEach-Object {
        $p = Join-Path $V4 $_; if (Test-Path -LiteralPath $p) { (Get-Item -LiteralPath $p).Length } else { 0 }
    } | Measure-Object -Sum).Sum) / 1MB, 2)
    $commits = git rev-list --count HEAD
    Info "V4 工作树干净：跟踪 $($tracked.Count) 个文件 / $sizeMB MB / $commits 条提交"
    $big = Get-ChildItem $V4 -Directory | Where-Object { $_.Name -in @('raw', 'parsed', 'cards', 'wiki', 'boards', 'tts', 'manim', 'exports', 'inbox', 'manifests', '_archive', '_build', 'media') }
    $bigMB = [math]::Round((($big | ForEach-Object {
        (Get-ChildItem $_.FullName -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
    } | Measure-Object -Sum).Sum) / 1MB, 1)
    Info "产物目录 $($big.Count) 个 / $bigMB MB（不进版本库，平移即可）"
} finally { Pop-Location }

# ---------- 1. 合并历史 ----------
Step '1' "subtree 合并历史到 $Prefix/"
Act "git subtree add --prefix=$Prefix v4-local master --squash=false"
Info '  保留 V4 全部提交；Agent 侧新增一条 merge 提交'
Info '  V4 的 .gitignore 会作为 production/.gitignore 一起进入，产物仍被忽略（git 尊重嵌套 .gitignore）'
if ($Execute) {
    Push-Location $Agent
    try { git subtree add --prefix=$Prefix v4-local master } finally { Pop-Location }
}

# ---------- 2. 产物平移 ----------
Step '2' '未跟踪产物平移到 production/'
$dirs = @('raw', 'parsed', 'cards', 'wiki', 'boards', 'tts', 'manim', 'exports', 'inbox', 'manifests', '_archive', '_build', 'media')
foreach ($d in $dirs) {
    $src = Join-Path $V4 $d
    if (-not (Test-Path -LiteralPath $src)) { continue }
    $dst = Join-Path (Join-Path $Agent $Prefix) $d
    Act "Move-Item $d -> $Prefix\$d"
    if ($Execute) {
        # 目标已有同目录（subtree 带来的 .gitkeep/sample）时用 robocopy /MOVE 合并而非覆盖目录
        if (Test-Path -LiteralPath $dst) {
            & robocopy $src $dst /MOVE /E /NFL /NDL /NJH /NJS /NC /NS | Out-Null
            if ($LASTEXITCODE -ge 8) { throw "robocopy 失败（$d）：exit $LASTEXITCODE" }
        } else {
            Move-Item -LiteralPath $src -Destination $dst
        }
    }
}
Info '  只搬未跟踪内容；同名 sample/.gitkeep 已由 subtree 带入，robocopy 负责合并'

# ---------- 3. 校验 ----------
Step '3' '合并后校验'
Info "pwsh -File $Prefix\scripts\check_all.py 的等价：python $Prefix\scripts\check_all.py"
Info "  cd $Prefix; bc --help   （bc_bootstrap 向上找 cards/ + scripts/boardcraft.py，子目录自身即工作区）"
Info "  cd $Agent; bc --help    → 应报错 exit 2（根不是工作区）；需要时设 BOARDCRAFT_ROOT=$Agent\$Prefix"
Info '  六道门禁的 license 段依赖 pwsh，Windows 本机可直接跑'
if ($Execute) {
    Push-Location (Join-Path $Agent $Prefix)
    try { python scripts\check_all.py } finally { Pop-Location }
}

# ---------- 4. CI 归位 ----------
Step '4' 'CI 归位（GitHub 只认根 .github/workflows）'
Act "把 $Prefix/.github/workflows/gate.yml 合并为根 .github/workflows/production-gate.yml"
Info '  必须加 defaults.run.working-directory: production，并把 path 过滤器限定到 production/**'
Info '  Agent 仓私有、无远端 → 该 workflow 暂不会触发，但文件先归位，避免将来开远端时漏配'
Info '  本脚本不改 workflow 内容（需人工确认路径过滤器），只提示'

# ---------- 5. 旧仓处置 ----------
Step '5' '旧仓处置（不删除）'
$bak = "$V4.merged-" + (Get-Date -Format 'yyyyMMdd')
Act "Rename-Item $V4 -> $bak"
Info '  确认 production/ 稳定后再人工删除；.backup/ 与远端仍保留'
if ($Execute) { Rename-Item -LiteralPath $V4 -NewName (Split-Path $bak -Leaf) }

Write-Host "`n=== $mode 完成 ===" -ForegroundColor Green
if (-not $Execute) {
    Write-Host '未改动任何文件。确认无误后执行：pwsh -File scripts\migrate-v4.ps1 -Execute' -ForegroundColor Yellow
}
