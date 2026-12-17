# repo-gen-mcp 四目标：build / test / fixtures / gate
# T806 的门禁入口（KML-G4 的生成段）：
#   - 清单自检 0 problem；六科齐全、基座 env 已声明
#   - 离线全链演练跑得通且标 degraded（缺适配器不中断）
#   - gen_script 契约：有占位放行 / 裸数字拦下 / 未声明无公式拦下
#   - gen_board 只落一份 board.json；目录里已有 bom*.json 时 E_MULTI_BOARD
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
    Write-Host '[fixtures] 重建 manifest-gap / adapter-ready 两份临时清单' -ForegroundColor Cyan
    & $py (Join-Path $here 'tests\make_fixtures.py')
    if ($LASTEXITCODE -ne 0) { throw 'fixture 生成失败' }
}

function Invoke-Gate {
    Invoke-Build
    Invoke-Test
    Invoke-Fixtures

    Write-Host '[gate] 清单自检必须 0 problem' -ForegroundColor Cyan
    & $py -m gen_mcp.cli audit | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '适配器清单自检未通过（六科不全或基座 env 未声明）' }

    Write-Host '[gate] 正例：离线全链跑通且标 degraded（缺适配器不中断）' -ForegroundColor Cyan
    $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("bc-gen-gate-" + [guid]::NewGuid().ToString('N'))
    $out = & $py -m gen_mcp.cli chain --subject acc --kp kp-acc-03-02 --out $tmp `
        --calcs '[{"formula_id":"acc-dep-straight-line","inputs":{"cost":1000000,"useful_life":5}}]'
    if ($LASTEXITCODE -ne 0) { throw '离线全链未跑通' }
    $joined = $out -join "`n"
    if ($joined -notmatch '"degraded": true') { throw '缺适配器未标 degraded' }
    if ($joined -notmatch 'E_ADAPTER_MISSING') { throw '缺适配器未给 E_ADAPTER_MISSING' }
    if ($joined -notmatch 'board\.json') { throw '未产出 board.json' }

    Write-Host '[gate] 唯一板书：产物目录只能有 board.json 一份' -ForegroundColor Cyan
    & $py -m gen_mcp.cli check --dir $tmp | Out-Null
    if ($LASTEXITCODE -ne 0) { throw '产物目录出现了第二份板书' }

    Write-Host '[gate] 负例：裸数字必须 E_BARE_NUMBER' -ForegroundColor Cyan
    $bad = Join-Path $tmp 'bad.md'
    Set-Content -LiteralPath $bad -Value '## 折旧' -Encoding UTF8
    Add-Content -LiteralPath $bad -Value '年折旧额为 192000 元。' -Encoding UTF8
    & $py -m gen_mcp.cli board --subject acc --kp kp-acc-03-02 --script-file $bad --out (Join-Path $tmp 'bad') | Out-Null
    if ($LASTEXITCODE -eq 0) { throw '裸数字未被拦下' }

    Write-Host '[gate] 负例：未声明无公式必须 E_NO_CALC_PLACEHOLDER' -ForegroundColor Cyan
    $noDecide = & $py -m gen_mcp.cli script --subject acc --kp kp-acc-01-01 2>&1
    if ($LASTEXITCODE -eq 0) { throw 'calcs/no_formula 都不给却被放行' }
    if (($noDecide -join "`n") -notmatch 'E_NO_CALC_PLACEHOLDER') { throw '错误码不是 E_NO_CALC_PLACEHOLDER' }

    Write-Host '[gate] 负例：目录已有 bom*.json 必须 E_MULTI_BOARD' -ForegroundColor Cyan
    $dirty = Join-Path $tmp 'dirty'
    New-Item -ItemType Directory -Path $dirty -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $dirty 'bom-v1.json') -Value '{}' -Encoding UTF8
    $multi = & $py -m gen_mcp.cli board --subject acc --kp kp-acc-01-01 --out $dirty --no-formula 2>&1
    if ($LASTEXITCODE -eq 0) { throw '第二份板书未被拦下' }
    if (($multi -join "`n") -notmatch 'E_MULTI_BOARD') { throw '错误码不是 E_MULTI_BOARD' }

    Write-Host '[gate] 负例：清单缺科目必须 E_ADAPTER_MISSING 且仍能出稿' -ForegroundColor Cyan
    $env:BOARDCRAFT_ADAPTER_MANIFEST = Join-Path $fixtures 'manifest-gap.json'
    try {
        $gap = & $py -m gen_mcp.cli script --subject tax --kp kp-tax-01-01 --no-formula
        if ($LASTEXITCODE -ne 0) { throw '缺科目时链路被打断（应 degraded 放行）' }
        if (($gap -join "`n") -notmatch 'E_ADAPTER_MISSING') { throw '缺科目未标 E_ADAPTER_MISSING' }
    }
    finally {
        Remove-Item Env:\BOARDCRAFT_ADAPTER_MANIFEST -ErrorAction SilentlyContinue
    }

    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host '[gate] PASS' -ForegroundColor Green
}

switch ($Task) {
    'build' { Invoke-Build }
    'test' { Invoke-Test }
    'fixtures' { Invoke-Fixtures }
    'gate' { Invoke-Gate }
    'all' { Invoke-Build; Invoke-Test; Invoke-Fixtures }
}
