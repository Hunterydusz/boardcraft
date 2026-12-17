# test-check-agents.ps1
# 门禁自测：1 个基线正例 + 4 个负例，验证 check-agents-consistency.ps1 会真的失败。
# 用临时目录构造 fixture，不污染仓库。
param([switch]$Keep)

$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$script = Join-Path $PSScriptRoot 'check-agents-consistency.ps1'
$tmpRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("bc-agents-fixture-" + [guid]::NewGuid().ToString('N').Substring(0, 8))

function New-Fixture([string]$name) {
    $dir = Join-Path $tmpRoot $name
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $repo 'AGENTS.md') -Destination (Join-Path $dir 'AGENTS.md')
    $skills = Join-Path $dir 'skills'
    New-Item -ItemType Directory -Path $skills -Force | Out-Null
    # 复刻真实仓库的全部技能包，base 正例才与台账行数自洽；
    # 不写死包名，新增包不需要改自测。
    foreach ($pkg in Get-ChildItem -LiteralPath (Join-Path $repo 'skills') -Directory |
            Where-Object { -not $_.Name.StartsWith('_') }) {
        Copy-Item -LiteralPath $pkg.FullName -Destination (Join-Path $skills $pkg.Name) -Recurse
        # 去掉 pycache，避免无关噪声
        Get-ChildItem -Path (Join-Path $skills $pkg.Name) -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
    return $dir
}

function Edit-SkillJson([string]$fixture, [string]$dirName, [scriptblock]$mutate) {
    $p = Join-Path $fixture "skills\$dirName\skill.json"
    $sj = Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json
    & $mutate $sj
    $sj | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $p -Encoding UTF8
}

function Add-LedgerRow([string]$fixture, [string]$name) {
    $p = Join-Path $fixture 'AGENTS.md'
    $lines = Get-Content -LiteralPath $p -Encoding UTF8
    $idx = ($lines | Select-String -Pattern '^\|\s*`repo-lint-mcp`' | Select-Object -First 1).LineNumber
    $row = "| ``$name`` | on-demand | (fixture) | Apache-2.0 | 负例 |"
    $out = @()
    $out += $lines[0..($idx - 1)]
    $out += $row
    if ($idx -lt $lines.Count) { $out += $lines[$idx..($lines.Count - 1)] }
    Set-Content -LiteralPath $p -Value $out -Encoding UTF8
}

function Invoke-Gate([string]$fixture) {
    $output = & pwsh -NoProfile -File $script -Root $fixture 2>&1
    return @{ Code = $LASTEXITCODE; Output = ($output -join "`n") }
}

$results = @()
function Check([string]$case, [int]$wantCode, [string]$wantText) {
    $r = Invoke-Gate (Join-Path $tmpRoot $case)
    $ok = ($r.Code -eq $wantCode) -and ($wantText -eq '' -or $r.Output -match [regex]::Escape($wantText))
    $label = if ($ok) { 'PASS' } else { 'FAIL' }
    $color = if ($ok) { 'Green' } else { 'Red' }
    Write-Host ("[{0}] {1}  exit={2}（期望 {3}）" -f $label, $case, $r.Code, $wantCode) -ForegroundColor $color
    if (-not $ok) {
        Write-Host $r.Output -ForegroundColor DarkGray
    }
    $script:results += $ok
}

try {
    # ---- 正例：真实仓库的副本 ----
    $null = New-Fixture 'base'
    Check 'base' 0 'PASS'

    # ---- 负例 1：name 与目录名不一致（第二同） ----
    $f = New-Fixture 'name-mismatch'
    Edit-SkillJson $f 'repo-lint-mcp' { param($sj) $sj.name = 'repo-other-mcp' }
    Check 'name-mismatch' 1 '第二同不成立'

    # ---- 负例 2：skills/ 下出现 bc- 前缀目录 ----
    $f = New-Fixture 'bc-prefix'
    $badDir = Join-Path $f 'skills\bc-tts-kit'
    New-Item -ItemType Directory -Path $badDir -Force | Out-Null
    $sj = Get-Content -LiteralPath (Join-Path $f 'skills\repo-lint-mcp\skill.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $sj.name = 'bc-tts-kit'
    $sj | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath (Join-Path $badDir 'skill.json') -Encoding UTF8
    Check 'bc-prefix' 1 'bc- 前缀目录'

    # ---- 负例 3：台账有、磁盘无（幽灵条目） ----
    $f = New-Fixture 'ghost-row'
    Add-LedgerRow $f 'repo-ghost-mcp'
    Check 'ghost-row' 1 '台账有、磁盘无'

    # ---- 负例 4：进程名与 name 不一致（第四同） ----
    $f = New-Fixture 'server-name'
    $srv = Join-Path $f 'skills\repo-lint-mcp\src\lint_mcp\server.py'
    (Get-Content -LiteralPath $srv -Raw -Encoding UTF8).Replace('SERVER_NAME = "repo-lint-mcp"', 'SERVER_NAME = "lint-daemon"') |
        Set-Content -LiteralPath $srv -Encoding UTF8
    Check 'server-name' 1 '第四同不成立'
}
finally {
    if (-not $Keep -and (Test-Path -LiteralPath $tmpRoot)) {
        Remove-Item -LiteralPath $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue
    } elseif ($Keep) {
        Write-Host "fixture 保留在 $tmpRoot" -ForegroundColor DarkGray
    }
}

$fail = ($results | Where-Object { -not $_ }).Count
if ($fail -gt 0) {
    Write-Host ""
    Write-Host ("自测 FAIL：{0}/{1} 条不符合预期" -f $fail, $results.Count) -ForegroundColor Red
    exit 1
}
Write-Host ""
Write-Host ("自测 PASS：{0} 个用例全部符合预期（1 正 4 负）" -f $results.Count) -ForegroundColor Green
exit 0
