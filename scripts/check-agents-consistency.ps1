# check-agents-consistency.ps1
# 台账 ↔ 磁盘双向一致 + 命名四同 + skills/ 目录约束（BC-DEC-ORC-002）
#
# 四同口径：目录名 = skill.json.name = AGENTS.md 台账首列 = 进程名（MCP serverInfo.name）
# 退出码：0 通过 / 1 有阻断级问题
param(
    [string]$Root = (Split-Path $PSScriptRoot -Parent),
    [switch]$Quiet
)

$ErrorActionPreference = 'Stop'

$NamePattern = '^repo-[a-z0-9]+(-[a-z0-9]+)*-mcp$'
$ForbiddenInSlug = @('bc', 'kit', 'master')
$errors = New-Object System.Collections.Generic.List[string]
$warnings = New-Object System.Collections.Generic.List[string]

function Add-Err([string]$msg) { $script:errors.Add($msg) }
function Add-Warn([string]$msg) { $script:warnings.Add($msg) }

# ---------- 1. 解析 AGENTS.md 台账 ----------
$agentsPath = Join-Path $Root 'AGENTS.md'
$ledger = @{}
if (-not (Test-Path -LiteralPath $agentsPath)) {
    Add-Err "缺少 AGENTS.md：$agentsPath"
} else {
    $lines = Get-Content -LiteralPath $agentsPath -Encoding UTF8
    $inSection = $false
    $sectionTitle = ''
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $line = $lines[$i]
        if ($line -match '^##\s') {
            $inSection = $line -match '技能台账'
            if ($inSection) { $sectionTitle = $line.Trim() }
            continue
        }
        if (-not $inSection) { continue }
        # 台账行形如：| `repo-lint-mcp` | on-demand | ... |
        if ($line -match '^\|\s*`([^`]+)`\s*\|') {
            $name = $Matches[1]
            if ($ledger.ContainsKey($name)) {
                Add-Err "台账重复登记：$name（第 $($i + 1) 行）"
            } else {
                $ledger[$name] = $i + 1
            }
        }
    }
    if ($ledger.Count -eq 0 -and -not $sectionTitle) {
        Add-Warn '未找到「技能台账」小节；当前视为空台账'
    }
}

# ---------- 2. 扫描磁盘 ----------
$skillsDir = Join-Path $Root 'skills'
$disk = @{}
if (-not (Test-Path -LiteralPath $skillsDir)) {
    Add-Warn "没有 skills/ 目录：$skillsDir"
} else {
    foreach ($d in Get-ChildItem -LiteralPath $skillsDir -Directory) {
        if ($d.Name.StartsWith('_')) { continue }   # _schema 等非技能目录

        if ($d.Name.StartsWith('bc-')) {
            Add-Err "skills/ 下不得出现 bc- 前缀目录：$($d.Name)（bc-* 只是 Kit 产品名，见 BC-DEC-ORC-002）"
        }

        $skillJson = Join-Path $d.FullName 'skill.json'
        if (-not (Test-Path -LiteralPath $skillJson)) {
            Add-Err "目录缺 skill.json：$($d.Name)"
            $disk[$d.Name] = $null
            continue
        }

        try {
            $sj = Get-Content -LiteralPath $skillJson -Raw -Encoding UTF8 | ConvertFrom-Json
        } catch {
            Add-Err "skill.json 不是合法 JSON：$($d.Name) —— $($_.Exception.Message)"
            $disk[$d.Name] = $null
            continue
        }
        $disk[$d.Name] = $sj

        # --- 必填字段 ---
        foreach ($f in @('schema_version', 'name', 'version', 'license', 'lifecycle', 'tools')) {
            if ($null -eq $sj.$f -or ($sj.$f -is [string] -and -not $sj.$f)) {
                Add-Err "$($d.Name)/skill.json 缺必填字段：$f"
            }
        }

        # --- 第二同：name 与目录名 ---
        if ($sj.name -ne $d.Name) {
            Add-Err "$($d.Name)：skill.json.name = '$($sj.name)' ≠ 目录名（第二同不成立）"
        }

        # --- 命名形态 ---
        if ($sj.name -and $sj.name -notmatch $NamePattern) {
            Add-Err "$($d.Name)：name '$($sj.name)' 不符合 repo-<slug>-mcp"
        }
        if ($sj.name) {
            $slug = $sj.name -replace '^repo-', '' -replace '-mcp$', ''
            foreach ($bad in $ForbiddenInSlug) {
                if (@($slug -split '-') -contains $bad) {
                    Add-Err "$($d.Name)：slug 含禁用词 '$bad'（只描述能力，不带 bc/kit/master）"
                }
            }
            if ($slug -match 'mcp') {
                Add-Err "$($d.Name)：slug 重复出现 'mcp'"
            }
        }

        # --- 许可 ---
        if ($sj.license -and ($sj.license -eq 'UNKNOWN' -or $sj.license.Trim() -eq '')) {
            Add-Err "$($d.Name)：license 为 UNKNOWN/空，加载门禁会 BLOCK"
        }

        # --- 工具契约 ---
        if ($sj.tools) {
            if (@($sj.tools).Count -eq 0) { Add-Err "$($d.Name)：tools 为空" }
            foreach ($t in @($sj.tools)) {
                if (-not $t.name) { Add-Err "$($d.Name)：存在无名工具" }
                if (-not $t.input_schema) { Add-Err "$($d.Name)/$($t.name)：缺 input_schema" }
                if (-not $t.output_schema) {
                    Add-Err "$($d.Name)/$($t.name)：缺 output_schema"
                } elseif (-not $t.output_schema.properties.ok) {
                    Add-Err "$($d.Name)/$($t.name)：output_schema 必须含 ok"
                }
            }
        }

        # --- 快照 ---
        if ($sj.checkpoint -and $sj.checkpoint.snapshot_required) {
            $snapDir = Join-Path $d.FullName 'snapshot'
            if (-not (Test-Path -LiteralPath $snapDir)) {
                Add-Err "$($d.Name)：snapshot_required=true 但缺 snapshot/"
            } elseif (@(Get-ChildItem -LiteralPath $snapDir -File).Count -eq 0) {
                Add-Err "$($d.Name)：snapshot/ 为空"
            }
        }

        # --- 第四同：进程名（serverInfo.name）与 name ---
        $srcDir = Join-Path $d.FullName 'src'
        if (Test-Path -LiteralPath $srcDir) {
            $hits = Select-String -Path (Join-Path $srcDir '**\*.py') -Pattern 'SERVER_NAME\s*=\s*["'']([^"'']+)["'']' -AllMatches -ErrorAction SilentlyContinue
            if (-not $hits) {
                # PowerShell 5/7 的 ** 通配差异兜底：递归取文件再查
                $pyFiles = Get-ChildItem -LiteralPath $srcDir -Recurse -Filter *.py -File
                if ($pyFiles) {
                    $hits = $pyFiles | Select-String -Pattern 'SERVER_NAME\s*=\s*["'']([^"'']+)["'']' -AllMatches
                }
            }
            foreach ($h in @($hits)) {
                foreach ($m in $h.Matches) {
                    $serverName = $m.Groups[1].Value
                    if ($serverName -ne $sj.name) {
                        Add-Err "$($d.Name)：进程名 SERVER_NAME='$serverName' ≠ name='$($sj.name)'（第四同不成立）"
                    }
                }
            }
        }
    }
}

# ---------- 3. 双向比对 ----------
foreach ($name in $disk.Keys) {
    if (-not $ledger.ContainsKey($name)) {
        Add-Err "磁盘有、台账无：$name（未登记的包不会被 Hermes 发现）"
    }
}
foreach ($name in $ledger.Keys) {
    if (-not $disk.ContainsKey($name)) {
        Add-Err "台账有、磁盘无：$name（AGENTS.md 第 $($ledger[$name]) 行；会造成幽灵条目）"
    }
}

# ---------- 4. 汇报 ----------
if (-not $Quiet) {
    Write-Host ''
    Write-Host "根目录：$Root" -ForegroundColor DarkGray
    Write-Host ("磁盘技能包 {0} 个，台账 {1} 行" -f $disk.Count, $ledger.Count) -ForegroundColor DarkGray
    foreach ($name in ($disk.Keys | Sort-Object)) {
        $sj = $disk[$name]
        $ver = if ($sj) { $sj.version } else { '—' }
        $lic = if ($sj) { $sj.license } else { '—' }
        $tag = if ($ledger.ContainsKey($name)) { 'OK ' } else { '台账缺' }
        Write-Host ("  [{0}] {1}  v{2}  {3}" -f $tag, $name, $ver, $lic)
    }
}

foreach ($w in $warnings) { Write-Host "[WARN] $w" -ForegroundColor Yellow }

if ($errors.Count -gt 0) {
    foreach ($e in $errors) { Write-Host "[ERROR] $e" -ForegroundColor Red }
    Write-Host ""
    Write-Host ("agents 门禁 FAIL：{0} 个阻断级问题" -f $errors.Count) -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host ("agents 门禁 PASS：{0} 个技能包，命名四同全部成立，台账与磁盘双向一致" -f $disk.Count) -ForegroundColor Green
exit 0
