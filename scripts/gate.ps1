# gate.ps1 — BoardCraft.Agent 编排层统一门禁入口（AG1–AG8）
# AG1 agents 命名/台账一致性（T007）
# AG2 资产分层与重叠（BC-DEC-ORC-005）
# AG3 公开边界（BC-DEC-ORC-008 / .publicignore）
# AG4 agents 门禁自测
# AG5 各已交付技能包 gate（T208 lint / T801 kp / T803 eval / T804 calc）
# AG6 KML 考点级评测（T805：G3 覆盖 + G4 回归 + 判定自测）
# AG7 工单状态标记唯一性（T805：下一张工单可被确定算出）
# AG8 签字来源防伪（T802A：已签条目的签字人不得是代理标识）
# 用法：pwsh -File scripts\gate.ps1 [-SkipSkillGates]
param([switch]$SkipSkillGates)

$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$failed = @()

Write-Host '=== [AG1] agents 命名四同与台账一致性 ===' -ForegroundColor Cyan
& pwsh -NoProfile -File (Join-Path $PSScriptRoot 'check-agents-consistency.ps1')
if ($LASTEXITCODE -ne 0) { $failed += 'check-agents-consistency' }

Write-Host ''
Write-Host '=== [AG2] 资产分层与重叠（BC-DEC-ORC-005）===' -ForegroundColor Cyan
& python (Join-Path $PSScriptRoot 'inventory-assets.py')
if ($LASTEXITCODE -ne 0) { $failed += 'inventory-assets' }

Write-Host ''
Write-Host '=== [AG3] 公开边界（.publicignore，BC-DEC-ORC-008）===' -ForegroundColor Cyan
# fail-closed：任何未登记文件都会让这一段失败，避免新文件被默认公开
& python (Join-Path $PSScriptRoot 'check-public-boundary.py')
if ($LASTEXITCODE -ne 0) { $failed += 'check-public-boundary' }

Write-Host ''
Write-Host '=== [AG4] agents 门禁自测（1 正 4 负） ===' -ForegroundColor Cyan
& pwsh -NoProfile -File (Join-Path $PSScriptRoot 'test-check-agents.ps1')
if ($LASTEXITCODE -ne 0) { $failed += 'test-check-agents' }

if (-not $SkipSkillGates) {
    Write-Host ''
    Write-Host '=== [AG5] 技能包 gate ===' -ForegroundColor Cyan
    # 自动发现：skills/<pkg>/tasks.ps1 且未被显式排除的都跑，避免新包漏挂门禁
    $skip = @('bc-game-kit')
    $pkgs = Get-ChildItem -LiteralPath (Join-Path $repo 'skills') -Directory |
        Where-Object { -not $_.Name.StartsWith('_') -and $skip -notcontains $_.Name } |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'tasks.ps1') } |
        Sort-Object Name
    if (-not $pkgs) { Write-Host '  （无可跑的技能包 gate）' -ForegroundColor Yellow }
    foreach ($pkg in $pkgs) {
        Write-Host "--- $($pkg.Name) ---" -ForegroundColor DarkCyan
        & pwsh -NoProfile -File (Join-Path $pkg.FullName 'tasks.ps1') gate
        if ($LASTEXITCODE -ne 0) { $failed += $pkg.Name }
    }
}

Write-Host ''
Write-Host '=== [AG6] KML 考点级评测（G3 覆盖 / G4 回归） ===' -ForegroundColor Cyan
# 先自测判定逻辑：判定函数自己错了，后面的 PASS 都是假的
& python (Join-Path $PSScriptRoot 'test_kml_eval.py')
if ($LASTEXITCODE -ne 0) { $failed += 'test-kml-eval' }

# G3：--require-built 而不是字面口径，因为当前 frozen=0，字面口径是空集恒真（假绿）
& python (Join-Path $PSScriptRoot 'kml_eval.py') coverage --require-built
if ($LASTEXITCODE -ne 0) { $failed += 'KML-G3' }

# G4：首次跑没有基线会自动建立；之后每次都必须无退化
& python (Join-Path $PSScriptRoot 'kml_eval.py') regress
if ($LASTEXITCODE -ne 0) { $failed += 'KML-G4' }

Write-Host ''
Write-Host '=== [AG7] 工单状态标记唯一性（下一张可被算出） ===' -ForegroundColor Cyan
# 只认标题尾部 `—— **`done`（日期）**`。两种写法并存会让 next-ticket 把已完成的
# 工单再派一次、或把未完成的跳过，属于「状态不可信」，必须拦住。
& pwsh -NoProfile -File (Join-Path $PSScriptRoot 'next-ticket.ps1') -Check
if ($LASTEXITCODE -ne 0) { $failed += 'next-ticket-check' }

Write-Host ''
Write-Host '=== [AG8] 签字来源防伪（已签条目必须签的是人） ===' -ForegroundColor Cyan
# 拦得住的是「让模型给自己盖章」这种最省事的造假；拦不住的是「人签了但没真核」，
# 那部分只能靠 T802 的人工责任，不靠脚本。
& python (Join-Path $PSScriptRoot 'kp_signoff.py') verify
if ($LASTEXITCODE -ne 0) { $failed += 'kp-signoff-verify' }

Write-Host ''
Write-Host '=== [AG9] 静态检查（与公开仓 public-ci 同一口径：ruff E9+F） ===' -ForegroundColor Cyan
# 为什么放在本地：公开仓 CI 只跑 ruff --select E9,F，本地此前不跑任何 Python lint，
# 结果是「F401 未用导入」这类问题本地全绿、推上公开仓才红（2026-12-17 实际踩到：
# kp_signoff.py 的 io / Optional 未使用）。口径必须一致，否则本地门禁给的是假绿。
# 只取 E9（语法错）+F（未定义名、未用导入），不追求全量风格规则，避免噪音淹没真问题。
$ruffOK = $true
& python -m ruff --version *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host '[AG9] SKIP：本机未装 ruff（pip install ruff 后可开启；CI 仍会拦）' -ForegroundColor Yellow
    $ruffOK = $false
}
if ($ruffOK) {
    Push-Location (Split-Path $PSScriptRoot -Parent)
    & python -m ruff check scripts skills --select E9,F
    if ($LASTEXITCODE -ne 0) { $failed += 'ruff-E9F' }
    Pop-Location
}

Write-Host ''
if ($failed.Count -gt 0) {
    Write-Host ("门禁 FAIL：{0}" -f ($failed -join ', ')) -ForegroundColor Red
    exit 1
}
Write-Host '门禁 PASS：全部通过' -ForegroundColor Green
exit 0
