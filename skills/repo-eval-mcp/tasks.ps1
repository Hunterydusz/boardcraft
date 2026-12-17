# repo-eval-mcp 四目标：build / test / fixtures / gate
# T803 的门禁入口：真实库结构合规 + 正例出分 + 两个负例（E_EVAL_MISSING / E_DATA_LEAK）
param(
    [Parameter(Position = 0)]
    [ValidateSet('build', 'test', 'fixtures', 'gate', 'all')]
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

function Invoke-Fixtures {
    Write-Host '[fixtures] 重建负例数据根' -ForegroundColor Cyan
    & $py (Join-Path $here 'tests\make_fixtures.py')
    if ($LASTEXITCODE -ne 0) { throw 'fixture 生成失败' }
}

function Invoke-Gate {
    Invoke-Build
    Invoke-Test
    Invoke-Fixtures

    Write-Host '[gate] 真实库题集结构必须 0 error（T803）' -ForegroundColor Cyan
    & $py -m eval_mcp.cli validate --subject acc --expect-ok | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '真实库题集校验未通过' }

    Write-Host '[gate] 正例：合格板书出四分且放行' -ForegroundColor Cyan
    & $py -m eval_mcp.cli run --kp-id kp-acc-19-02 --board (Join-Path $fixtures 'board-19-02.json') --expect-ok | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '正例未放行' }

    Write-Host '[gate] 负例：无题集必须 E_EVAL_MISSING' -ForegroundColor Cyan
    & $py -m eval_mcp.cli run --kp-id kp-acc-19-02 --board (Join-Path $fixtures 'board-19-02.json') --data-root (Join-Path $fixtures 'missing') | Out-Null
    $code = $LASTEXITCODE
    if ($code -eq 0) { throw '缺题集却返回成功' }
    $out = & $py -m eval_mcp.cli run --kp-id kp-acc-19-02 --board (Join-Path $fixtures 'board-19-02.json') --data-root (Join-Path $fixtures 'missing')
    if (-not ($out -match 'E_EVAL_MISSING')) { throw '缺题集未返回 E_EVAL_MISSING' }

    Write-Host '[gate] 负例：题集被训练集引用必须 E_DATA_LEAK' -ForegroundColor Cyan
    $out = & $py -m eval_mcp.cli validate --subject acc --data-root (Join-Path $fixtures 'leak')
    if (-not ($out -match 'E_DATA_LEAK')) { throw '未检测到训练集与题集串用' }

    Write-Host '[gate] 覆盖进度（不要求满，仅供参考）' -ForegroundColor Cyan
    & $py -m eval_mcp.cli validate --subject acc | Select-String -Pattern '"covered"|"expected"'

    Write-Host '[gate] PASS' -ForegroundColor Green
}

switch ($Task) {
    'build' { Invoke-Build }
    'test' { Invoke-Test }
    'fixtures' { Invoke-Fixtures }
    'gate' { Invoke-Gate }
    'all' { Invoke-Build; Invoke-Test; Invoke-Fixtures }
}
