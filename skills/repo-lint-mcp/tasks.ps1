# repo-lint-mcp 四目标：build / test / snapshot / gate
# 用法：pwsh -File skills\repo-lint-mcp\tasks.ps1 gate
param(
    [Parameter(Position = 0)]
    [ValidateSet('build', 'test', 'snapshot', 'gate', 'all')]
    [string]$Task = 'gate'
)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$env:PYTHONPATH = Join-Path $here 'src'
$py = 'python'

function Invoke-Build {
    Write-Host '[build] compileall src' -ForegroundColor Cyan
    & $py -m compileall -q (Join-Path $here 'src') | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'compileall 失败' }
    # skill.json 必须可解析，且 name 与目录名一致（命名四同的第一同）
    $skill = Get-Content (Join-Path $here 'skill.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $dirName = Split-Path $here -Leaf
    if ($skill.name -ne $dirName) { throw "skill.json.name=$($skill.name) 与目录名 $dirName 不一致" }
    Write-Host "[build] OK skill.json name=$($skill.name) version=$($skill.version)" -ForegroundColor Green
}

function Invoke-Test {
    Write-Host '[test] unittest discover' -ForegroundColor Cyan
    & $py -m unittest discover -s (Join-Path $here 'tests') -p 'test_*.py' -v
    if ($LASTEXITCODE -ne 0) { throw '单元/契约测试失败' }
    Write-Host '[test] OK' -ForegroundColor Green
}

function Invoke-Snapshot {
    Write-Host '[snapshot] 记录规则行为基线' -ForegroundColor Cyan
    & $py -m lint_mcp.cli snapshot write
    if ($LASTEXITCODE -ne 0) { throw '快照写入失败' }
}

function Invoke-Gate {
    Invoke-Build
    Invoke-Test

    Write-Host '[gate] 正例必须 ok=true' -ForegroundColor Cyan
    & $py -m lint_mcp.cli lint --target (Join-Path $here 'tests\cases\ok-board') --expect-ok | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '正例未通过' }

    # 三条负例：缺考点 / 裸数字 / calc 不自洽 / 第二板书文件
    $negatives = @(
        @{ Case = 'bad-missing-kp'; Code = 'L102' },
        @{ Case = 'bad-bare-number'; Code = 'L201' },
        @{ Case = 'bad-calc-mismatch'; Code = 'L203' },
        @{ Case = 'bad-second-board'; Code = 'L210' }
    )
    foreach ($n in $negatives) {
        Write-Host "[gate] 负例 $($n.Case) 必须命中 $($n.Code)" -ForegroundColor Cyan
        & $py -m lint_mcp.cli lint --target (Join-Path $here "tests\cases\$($n.Case)") --expect-code $n.Code | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "负例 $($n.Case) 未按预期阻断" }
    }

    Write-Host '[gate] 快照一致（规则行为未漂移）' -ForegroundColor Cyan
    & $py -m lint_mcp.cli snapshot check
    if ($LASTEXITCODE -ne 0) { throw '快照漂移：规则行为变了但没更新 snapshot/gate.json' }

    Write-Host '[gate] PASS' -ForegroundColor Green
}

switch ($Task) {
    'build' { Invoke-Build }
    'test' { Invoke-Test }
    'snapshot' { Invoke-Snapshot }
    'gate' { Invoke-Gate }
    'all' { Invoke-Build; Invoke-Test; Invoke-Snapshot }
}
