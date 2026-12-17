# repo-kp-mcp 四目标：build / test / snapshot / gate
# KML-G1 的门禁入口：真实库 + 3 正例考点 + 3 负例 + 快照一致
param(
    [Parameter(Position = 0)]
    [ValidateSet('build', 'test', 'snapshot', 'gate', 'all')]
    [string]$Task = 'gate'
)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$env:PYTHONPATH = Join-Path $here 'src'
$py = 'python'
$fixtures = Join-Path $here 'tests\fixtures'

function Invoke-Build {
    Write-Host '[build] compileall src' -ForegroundColor Cyan
    & $py -m compileall -q (Join-Path $here 'src') | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'compileall 失败' }
    $skill = Get-Content (Join-Path $here 'skill.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $dirName = Split-Path $here -Leaf
    if ($skill.name -ne $dirName) { throw "skill.json.name=$($skill.name) 与目录名 $dirName 不一致" }
    Write-Host "[build] OK $($skill.name) v$($skill.version)（$(@($skill.tools).Count) 工具）" -ForegroundColor Green
}

function Invoke-Test {
    Write-Host '[test] unittest discover' -ForegroundColor Cyan
    & $py -m unittest discover -s (Join-Path $here 'tests') -p 'test_*.py'
    if ($LASTEXITCODE -ne 0) { throw '单元/契约测试失败' }
    Write-Host '[test] OK' -ForegroundColor Green
}

function Invoke-Snapshot {
    Write-Host '[snapshot] 记录规则行为基线' -ForegroundColor Cyan
    & $py -m kp_mcp.cli snapshot write
    if ($LASTEXITCODE -ne 0) { throw '快照写入失败' }
}

function Invoke-Gate {
    Invoke-Build
    Invoke-Test

    Write-Host '[gate] 真实库 data/kpo/acc 必须 0 error（G1）' -ForegroundColor Cyan
    & $py -m kp_mcp.cli validate --subject acc --expect-ok | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '真实库校验未通过' }

    Write-Host '[gate] 正例 3 个考点（ok-3kp）' -ForegroundColor Cyan
    & $py -m kp_mcp.cli validate --subject acc --data-root (Join-Path $fixtures 'ok-3kp') --expect-ok | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '正例未通过' }

    Write-Host '[gate] 正例的工具面：tree/get/coverage' -ForegroundColor Cyan
    & $py -m kp_mcp.cli tree --subject acc --data-root (Join-Path $fixtures 'ok-3kp') | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'kp_get_tree 失败' }
    & $py -m kp_mcp.cli get --kp-id kp-acc-01-02 --data-root (Join-Path $fixtures 'ok-3kp') | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'kp_get 失败' }
    & $py -m kp_mcp.cli coverage --kp-ids kp-acc-01-01,kp-acc-01-03 --data-root (Join-Path $fixtures 'ok-3kp') | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'kp_coverage 失败' }

    $negatives = @(
        @{ Case = 'cycle'; Code = 'KP-01'; Why = 'prereq 成环' },
        @{ Case = 'bad-formula'; Code = 'KP-02c'; Why = 'formulas 未登记' },
        @{ Case = 'empty-source'; Code = 'KP-03'; Why = 'source_refs 为空' }
    )
    foreach ($n in $negatives) {
        Write-Host "[gate] 负例 $($n.Case)（$($n.Why)）必须命中 $($n.Code)" -ForegroundColor Cyan
        & $py -m kp_mcp.cli validate --subject acc --data-root (Join-Path $fixtures $n.Case) --expect-code $n.Code | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "负例 $($n.Case) 未按预期阻断" }
    }

    Write-Host '[gate] 成环必须报出具体路径' -ForegroundColor Cyan
    $out = & $py -m kp_mcp.cli validate --subject acc --data-root (Join-Path $fixtures 'cycle')
    if (-not ($out -match 'kp-acc-01-01 → kp-acc-01-02 → kp-acc-01-01')) {
        throw 'KP-01 未给出具体环路径'
    }

    Write-Host '[gate] 快照一致（规则行为未漂移）' -ForegroundColor Cyan
    & $py -m kp_mcp.cli snapshot check
    if ($LASTEXITCODE -ne 0) { throw '快照漂移' }

    Write-Host '[gate] PASS' -ForegroundColor Green
}

switch ($Task) {
    'build' { Invoke-Build }
    'test' { Invoke-Test }
    'snapshot' { Invoke-Snapshot }
    'gate' { Invoke-Gate }
    'all' { Invoke-Build; Invoke-Test; Invoke-Snapshot }
}
