# repo-calc-mcp 四目标：build / test / fixtures / gate
# T804 的门禁入口（KML-G2）：
#   - 真实库 26 条公式结构自检 0 error
#   - tests/cases.json 的 26 条数值基准逐条命中
#   - 注入用例（__import__ / 属性链 / 下标 / 推导式 / lambda / 关键字参数）全部被拒
#   - 正例:calc_verify 放行；两个负例:E_CALC_MISMATCH / E_ROUNDING_LEAK 各命中一次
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
    Write-Host '[fixtures] 重建 replay/ stub/ board-ok.json' -ForegroundColor Cyan
    & $py (Join-Path $here 'tests\make_fixtures.py')
    if ($LASTEXITCODE -ne 0) { throw 'fixture 生成失败' }
}

function Invoke-Gate {
    Invoke-Build
    Invoke-Test
    Invoke-Fixtures

    Write-Host '[gate] KML-G2：真实库公式结构自检必须 0 error' -ForegroundColor Cyan
    & $py -m calc_mcp.cli audit | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '公式注册表结构自检未通过' }

    Write-Host '[gate] 正例：26 条数值基准逐条命中（含 steps 可复算）' -ForegroundColor Cyan
    # test_calc.py 的 TestNumeric / TestStepsReplayable 已覆盖，这里再走一次 CLI 主路径
    $out = & $py -m calc_mcp.cli solve --formula-id acc-dep-straight-line --inputs '{"cost":1000000,"residual_value":40000,"useful_life":5}'
    if ($LASTEXITCODE -ne 0) { throw 'CLI solve 正例失败' }
    if (-not ($out -match '"value_str": "192000"')) { throw 'CLI solve 结果与基准不符' }

    Write-Host '[gate] 正例：calc_verify 放行合格板书' -ForegroundColor Cyan
    & $py -m calc_mcp.cli verify --board (Join-Path $fixtures 'board-ok.json') --expect-ok | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'calc_verify 正例未放行' }

    Write-Host '[gate] 负例：板书值不符必须 E_CALC_MISMATCH' -ForegroundColor Cyan
    $bad = '{"blocks":[{"type":"formula","value":193000,"calc":{"formula_id":"acc-dep-straight-line","inputs":{"cost":1000000,"residual_value":40000,"useful_life":5}}}]}'
    & $py -m calc_mcp.cli verify --board $bad --expect-code E_CALC_MISMATCH | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '值不符未被拦下' }

    Write-Host '[gate] 负例：宿主层越权舍入必须 E_ROUNDING_LEAK' -ForegroundColor Cyan
    $leak = '{"blocks":[{"type":"formula","value":192000,"decimals":2,"calc":{"formula_id":"acc-dep-straight-line","inputs":{"cost":1000000,"residual_value":40000,"useful_life":5}}}]}'
    & $py -m calc_mcp.cli verify --board $leak --expect-code E_ROUNDING_LEAK | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '二次舍入未被拦下' }

    Write-Host '[gate] 负例：stub 条目不得进入 calc_solve' -ForegroundColor Cyan
    $stubOut = & $py -m calc_mcp.cli solve --formula-id acc-dep-straight-line --inputs '{"cost":1000000,"residual_value":40000,"useful_life":5}' --data-root (Join-Path $fixtures 'stub')
    # 注意：$stubOut 是多行数组，-notmatch 会逐元素判断，必须先拼成单个字符串
    if (($stubOut -join "`n") -notmatch 'E_FORMULA_NOT_ACTIVE') { throw 'stub 未被状态闸拦下' }

    Write-Host '[gate] 覆盖进度' -ForegroundColor Cyan
    & $py -m calc_mcp.cli list --subject acc | Select-String -Pattern '"count"|"active"' | Select-Object -First 2

    Write-Host '[gate] PASS' -ForegroundColor Green
}

switch ($Task) {
    'build' { Invoke-Build }
    'test' { Invoke-Test }
    'fixtures' { Invoke-Fixtures }
    'gate' { Invoke-Gate }
    'all' { Invoke-Build; Invoke-Test; Invoke-Fixtures }
}
