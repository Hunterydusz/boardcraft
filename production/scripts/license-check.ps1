<#
.SYNOPSIS
BoardCraft 许可门禁：自动检查各技能与依赖的许可黑名单。

.DESCRIPTION
在合入前门禁里核对三类许可来源，任一命中黑名单即 exit 1：

  1. 第三方 Python 依赖 —— pyproject.toml 的 [project].dependencies
     与 [project.optional-dependencies]
  2. 技能契约许可 —— skills/**/skill.json 与 repo-*/skill.json 里的
     license / dependencies.packages[].license
  3. 外部命令行工具 —— license-policy.json 登记的独立进程工具（ffmpeg、Blender 等）
  4. 禁用引用扫描 —— license-policy.json 的 forbiddenReferences：因许可问题被
     整体弃用的上游（如无 LICENSE 的 llm-wiki-skill），禁止以任何形式出现在
     仓库文本中（import、复制片段、路径、依赖声明都算）

判定规则（与 NOTICE 联动）：
  - 黑名单族（GPL / AGPL / SSPL / CPAL …）一律阻断；
  - 弱传染族（LGPL / MPL / EPL / CDDL …）降级为 WARN，但必须在 NOTICE 披露；
  - 未在 license-policy.json 登记的包记为 UNKNOWN，默认阻断；
  - 所有第三方包（含 ALLOW）都必须在 NOTICE 的依赖表中出现，否则阻断；
  - 独立进程调用的外部工具不计入衍生作品，但必须在 NOTICE §3 说明；
  - 命中 forbiddenReferences 一律 BLOCK，且不受 -AllowUnknown 影响（弃用是决策，不是待定）。

.PARAMETER Strict
  把 WARN 也视为失败（对外发版前跑一次）。

.PARAMETER AllowUnknown
  未登记的包不阻断、只告警（日常开发用，发版前不要带）。

.PARAMETER CheckInstalled
  额外核对本机已安装版本的真实许可元数据（需 python + importlib.metadata）。

.PARAMETER NoReport
  不写 JSON 报告（默认写 _build/reports/license-report.json 作为门禁证据）。

.PARAMETER Only
  只跑某一类来源：deps / skills / tools / refs（默认 all）。

.EXAMPLE
  pwsh -File scripts/license-check.ps1
  pwsh -File scripts/license-check.ps1 -Strict
  pwsh -File scripts/license-check.ps1 -Only skills
  pwsh -File scripts/license-check.ps1 -Only refs

.NOTES
  退出码：0 通过；1 阻断。
  依赖：PowerShell 7+、零外部模块（纯标准库实现）。
#>

[CmdletBinding()]
param(
    [string]$RepoRoot = "",
    [string]$PolicyPath = "",
    [string]$ReportPath = "",
    [ValidateSet("all", "deps", "skills", "tools", "refs")]
    [string]$Only = "all",
    [switch]$Strict,
    [switch]$AllowUnknown,
    [switch]$CheckInstalled,
    [switch]$NoReport
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# 控制台强制 UTF-8，避免中文表头在 pwsh / cmd 下乱码
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
} catch { }

# ───────────────────────────── 路径解析 ─────────────────────────────
$scriptDir = Split-Path -Parent $PSCommandPath
if ([string]::IsNullOrWhiteSpace($RepoRoot)) { $RepoRoot = Split-Path -Parent $scriptDir }
$RepoRoot = (Resolve-Path -LiteralPath $RepoRoot).Path

if ([string]::IsNullOrWhiteSpace($PolicyPath)) {
    $PolicyPath = Join-Path $RepoRoot "scripts/license-policy.json"
}
if ([string]::IsNullOrWhiteSpace($ReportPath)) {
    $ReportPath = Join-Path $RepoRoot "_build/reports/license-report.json"
}

Write-Host ""
Write-Host "=== 许可合规门禁 license-check ===" -ForegroundColor Cyan
Write-Host "仓库：$RepoRoot"
Write-Host "策略：$PolicyPath"

if (-not (Test-Path -LiteralPath $PolicyPath)) {
    Write-Host "[FAIL] 找不到许可策略文件：$PolicyPath" -ForegroundColor Red
    exit 1
}

$policy = Get-Content -LiteralPath $PolicyPath -Raw -Encoding UTF8 | ConvertFrom-Json

# ───────────────────────────── 工具函数 ─────────────────────────────
function Format-PackageName {
    <# 统一包名：小写，点/下划线统一成连字符，便于跨来源比对 #>
    param([string]$Name)
    if ([string]::IsNullOrWhiteSpace($Name)) { return "" }
    return ($Name.Trim().ToLowerInvariant() -replace '[._]', '-')
}

function Get-LicenseVerdict {
    <#
      按策略里的 rules 顺序做首次匹配（顺序很关键：LGPL 必须排在 GPL 前面）。
      返回 @{ Verdict = 'BLOCK|WARN|ALLOW|UNKNOWN'; Family = 'LGPL' }
    #>
    param([string]$License, $Policy)

    if ([string]::IsNullOrWhiteSpace($License)) {
        return @{ Verdict = 'UNKNOWN'; Family = '' }
    }

    $s = $License.Trim()
    foreach ($rule in $Policy.rules) {
        # 前向断言避免 "LGPL" 被 "GPL" 规则误伤
        $pattern = '(?i)(?<![A-Za-z0-9])' + [regex]::Escape($rule.pattern)
        if ($s -match $pattern) {
            return @{ Verdict = $rule.verdict.ToUpperInvariant(); Family = $rule.family }
        }
    }
    return @{ Verdict = 'UNKNOWN'; Family = '' }
}

function Get-DeclaredDependencies {
    <#
      解析 pyproject.toml，返回第三方依赖列表。
      不引第三方 TOML 解析器：只处理本项目实际用到的两种写法——
        dependencies = [ "a>=1", "b>=2" ]            （多行数组）
        extra = [ "c[all]>=1" ]                       （optional-dependencies 行内数组）
    #>
    param([string]$PyprojectPath)

    $result = [System.Collections.Generic.List[object]]::new()
    if (-not (Test-Path -LiteralPath $PyprojectPath)) { return $result }

    $lines = Get-Content -LiteralPath $PyprojectPath -Encoding UTF8
    $section = ''
    $inDepBlock = $false
    $inBuild = $false

    foreach ($rawLine in $lines) {
        $line = $rawLine

        # 去注释（只处理行内 # 注释；本项目 TOML 里没有字符串内含 # 的情况）
        $hashIdx = $line.IndexOf('#')
        if ($hashIdx -ge 0) { $line = $line.Substring(0, $hashIdx) }
        if ([string]::IsNullOrWhiteSpace($line)) { continue }

        # 段落切换
        if ($line -match '^\s*\[(?<sec>[^\]]+)\]\s*$') {
            $section = $Matches['sec'].Trim()
            $inBuild = $section -eq 'build-system'
            $inDepBlock = $false
            continue
        }
        # build-system 里的 setuptools 等构建期依赖不算运行期许可风险
        if ($inBuild) { continue }

        # [project] 下的多行 dependencies = [ ... ]
        if (-not $inDepBlock -and $section -eq 'project' -and $line -match '^\s*dependencies\s*=\s*\[') {
            $inDepBlock = $true
            $after = ($line -split '\[', 2)[1]
            foreach ($m in [regex]::Matches($after, '"([^"]+)"')) {
                $result.Add([pscustomobject]@{ Raw = $m.Groups[1].Value; Scope = 'runtime' })
            }
            if ($after -match '\]') { $inDepBlock = $false }
            continue
        }
        if ($inDepBlock) {
            foreach ($m in [regex]::Matches($line, '"([^"]+)"')) {
                $result.Add([pscustomobject]@{ Raw = $m.Groups[1].Value; Scope = 'runtime' })
            }
            if ($line -match '\]') { $inDepBlock = $false }
            continue
        }

        # [project.optional-dependencies] 的行内数组：tts = ["edge-tts>=7.0"]
        if ($section -eq 'project.optional-dependencies' -and $line -match '^\s*(?<extra>[A-Za-z0-9_.\-]+)\s*=\s*\[(?<body>.*)\]') {
            $extra = $Matches['extra']
            foreach ($m in [regex]::Matches($Matches['body'], '"([^"]+)"')) {
                $result.Add([pscustomobject]@{ Raw = $m.Groups[1].Value; Scope = "extra:$extra" })
            }
            continue
        }
    }
    return $result
}

function Split-Requirement {
    <# "markitdown[all]>=0.1.0" -> Name=markitdown, Spec=[all]>=0.1.0 #>
    param([string]$Raw)
    $name = ''
    $spec = ''
    if ($Raw -match '^\s*(?<name>[A-Za-z0-9._\-]+)(?<spec>.*)$') {
        $name = $Matches['name']
        $spec = $Matches['spec'].Trim()
    }
    return [pscustomobject]@{ Name = (Format-PackageName $name); Spec = $spec }
}

# ───────────────────────────── 采集：第三方依赖 ─────────────────────────────
$items = [System.Collections.Generic.List[object]]::new()
$pyproject = Join-Path $RepoRoot 'pyproject.toml'
$noticePath = Join-Path $RepoRoot 'NOTICE'
$noticeText = if (Test-Path -LiteralPath $noticePath) { Get-Content -LiteralPath $noticePath -Raw -Encoding UTF8 } else { '' }

# 策略里的包名索引也做归一化
$pkgIndex = @{}
if ($policy.packageLicenses) {
    foreach ($p in $policy.packageLicenses.PSObject.Properties) {
        $pkgIndex[(Format-PackageName $p.Name)] = [string]$p.Value
    }
}

if ($Only -in @('all', 'deps')) {
    $declared = Get-DeclaredDependencies -PyprojectPath $pyproject
    $seen = @{}
    foreach ($dep in $declared) {
        $req = Split-Requirement -Raw $dep.Raw
        if ([string]::IsNullOrWhiteSpace($req.Name)) { continue }
        $key = $req.Name
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true

        $license = if ($pkgIndex.ContainsKey($key)) { $pkgIndex[$key] } else { '' }
        $verdict = Get-LicenseVerdict -License $license -Policy $policy

        $items.Add([pscustomobject]@{
                Kind    = 'package'
                Name    = $req.Name
                Spec    = $req.Spec
                License = if ($license) { $license } else { '<未登记>' }
                Verdict = $verdict.Verdict
                Family  = $verdict.Family
                Scope   = $dep.Scope
                Note    = ''
            })
    }
}

# ───────────────────────────── 采集：技能契约 ─────────────────────────────
if ($Only -in @('all', 'skills')) {
    $skillFiles = @()
    $skillsDir = Join-Path $RepoRoot 'skills'
    if (Test-Path -LiteralPath $skillsDir) {
        $skillFiles += Get-ChildItem -LiteralPath $skillsDir -Recurse -Filter 'skill.json' -File
    }
    # 编排层技能：仓库根下的 repo-*/skill.json
    $skillFiles += Get-ChildItem -LiteralPath $RepoRoot -Directory -Filter 'repo-*' -ErrorAction SilentlyContinue |
        ForEach-Object { Join-Path $_.FullName 'skill.json' } |
        Where-Object { Test-Path -LiteralPath $_ } |
        ForEach-Object { Get-Item -LiteralPath $_ }

    foreach ($f in $skillFiles) {
        try {
            $j = Get-Content -LiteralPath $f.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        } catch {
            $items.Add([pscustomobject]@{
                    Kind = 'skill'; Name = $f.Directory.Name; Spec = ''
                    License = '<skill.json 解析失败>'; Verdict = 'BLOCK'; Family = ''
                    Scope = 'skill'; Note = $f.FullName
                })
            continue
        }

        $skillName = if ($j.PSObject.Properties.Name -contains 'skill_id') { $j.skill_id }
        elseif ($j.PSObject.Properties.Name -contains 'name') { $j.name }
        else { $f.Directory.Name }

        # 技能自身许可（repo-* 契约才有；BoardCraft 内建技能走项目 Apache-2.0）
        $selfLicense = ''
        if ($j.PSObject.Properties.Name -contains 'license') { $selfLicense = [string]$j.license }

        if ($selfLicense) {
            $v = Get-LicenseVerdict -License $selfLicense -Policy $policy
            $items.Add([pscustomobject]@{
                    Kind = 'skill'; Name = $skillName; Spec = ''
                    License = $selfLicense; Verdict = $v.Verdict; Family = $v.Family
                    Scope = 'skill:self'; Note = ''
                })
        } else {
            $items.Add([pscustomobject]@{
                    Kind = 'skill'; Name = $skillName; Spec = ''
                    License = "$($policy.projectLicense)（继承项目）"; Verdict = 'ALLOW'; Family = 'Apache'
                    Scope = 'skill:self'; Note = '未声明 license，按项目主许可处理'
                })
        }

        # repo-* 契约里的 dependencies.packages[].license
        if (($j.PSObject.Properties.Name -contains 'dependencies') -and
            ($j.dependencies.PSObject.Properties.Name -contains 'packages')) {
            foreach ($pkg in $j.dependencies.packages) {
                $pkgName = if ($pkg.PSObject.Properties.Name -contains 'name') { [string]$pkg.name } else { '<匿名>' }
                $pkgLicense = if ($pkg.PSObject.Properties.Name -contains 'license') { [string]$pkg.license } else { '' }
                $v = Get-LicenseVerdict -License $pkgLicense -Policy $policy
                $items.Add([pscustomobject]@{
                        Kind = 'package'; Name = (Format-PackageName $pkgName); Spec = ''
                        License = if ($pkgLicense) { $pkgLicense } else { '<未声明>' }
                        Verdict = $v.Verdict; Family = $v.Family
                        Scope = "skill:$skillName"; Note = ''
                    })
            }
        }
    }
}

# ───────────────────────────── 采集：外部命令行工具 ─────────────────────────────
if ($Only -in @('all', 'tools')) {
    if ($policy.externalTools) {
        foreach ($t in $policy.externalTools.PSObject.Properties) {
            $toolName = $t.Name
            $def = $t.Value
            $license = [string]$def.license
            $mode = if ($def.PSObject.Properties.Name -contains 'mode') { [string]$def.mode } else { 'separate-process' }
            $v = Get-LicenseVerdict -License $license -Policy $policy

            # 独立进程调用：不随仓分发、不静态链接，不构成衍生作品 → 降级为 ALLOW，
            # 但族名保留在备注里，供人工复核；NOTICE 披露仍是硬要求。
            $isSeparate = $mode -eq 'separate-process'
            $verdict = if ($isSeparate -and $v.Verdict -in @('BLOCK', 'WARN')) { 'ALLOW' } else { $v.Verdict }
            $note = if ($isSeparate) {
                if ($v.Verdict -in @('BLOCK', 'WARN')) {
                    "独立进程调用，不随仓分发，不构成衍生作品（原族 $($v.Family)）"
                } else {
                    '独立进程调用，许可宽松'
                }
            } else { $mode }

            $items.Add([pscustomobject]@{
                    Kind = 'tool'; Name = $toolName; Spec = ''
                    License = $license; Verdict = $verdict; Family = $v.Family
                    Scope = 'external'; Note = $note
                })
        }
    }
}

# ───────────────────────────── 可选：本机已装版本真实许可 ─────────────────────────────
if ($CheckInstalled -and $Only -in @('all', 'deps')) {
    $python = Get-Command python -ErrorAction SilentlyContinue
    if (-not $python) { $python = Get-Command python3 -ErrorAction SilentlyContinue }
    if ($python) {
        $probe = @'
import json, sys
from importlib import metadata
out = {}
for d in metadata.distributions():
    try:
        name = d.metadata["Name"]
        lic = d.metadata["License"] or ""
        cls = [c for c in (d.metadata.get_all("Classifier") or []) if c.startswith("License ::")]
        if not lic.strip() and cls:
            lic = cls[-1].split("::")[-1].strip()
        if name:
            out[name.lower().replace("_", "-").replace(".", "-")] = (lic or "").strip()[:80]
    except Exception:
        pass
print(json.dumps(out, ensure_ascii=False))
'@
        $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("bc-lic-{0}.py" -f [guid]::NewGuid().ToString('N'))
        try {
            Set-Content -LiteralPath $tmp -Value $probe -Encoding UTF8
            $raw = & $python.Source $tmp 2>$null
            if ($LASTEXITCODE -eq 0 -and $raw) {
                $installed = $raw | ConvertFrom-Json
                foreach ($it in $items) {
                    if ($it.Kind -ne 'package') { continue }
                    if ($installed.PSObject.Properties.Name -contains $it.Name) {
                        $real = [string]$installed.($it.Name)
                        if ($real) { $it.Note = ("本机元数据：" + $real) }
                    }
                }
            }
        } finally {
            Remove-Item -LiteralPath $tmp -ErrorAction SilentlyContinue
        }
    } else {
        Write-Host "[WARN] 未找到 python，跳过 -CheckInstalled" -ForegroundColor Yellow
    }
}

# ───────────────────────────── 判定：NOTICE 覆盖度 ─────────────────────────────
foreach ($it in $items) {
    # 所有第三方包 / 外部工具都必须在 NOTICE 登记
    if ($it.Kind -in @('package', 'tool')) {
        $probeName = $it.Name
        # NOTICE 里写的是原始大小写名（python-pptx / edge-tts），用正则在原文里找
        $found = $false
        if ($noticeText) {
            $escaped = [regex]::Escape($probeName)
            $found = $noticeText -match ('(?i)' + $escaped)
        }
        if (-not $found) {
            $it.Verdict = 'BLOCK'
            $it.Note = ($it.Note + ' / NOTICE 未登记').Trim(' ', '/')
        } elseif ($it.Verdict -in @('WARN', 'BLOCK')) {
            $it.Note = ($it.Note + ' / NOTICE 已披露').Trim(' ', '/')
        }
    }
}

# ───────────────────────────── 采集：禁用引用扫描 ─────────────────────────────
# 依赖检查只能拦住「写在清单里」的引用。真正的风险是隐性引入：把无 LICENSE 上游的
# 代码片段贴进来、在脚本里 import 它的路径、或者把包名写进 skill.json。所以这里对
# 全仓库文本做一遍字符串扫描，命中即 BLOCK，且不受 -AllowUnknown 影响。
if ($Only -in @('all', 'refs')) {
    $refRules = @()
    if (($policy.PSObject.Properties.Name -contains 'forbiddenReferences') -and $policy.forbiddenReferences) {
        $refRules = @($policy.forbiddenReferences)
    }

    if ($refRules.Count -eq 0) {
        Write-Host "禁用引用：策略未登记 forbiddenReferences，本类跳过" -ForegroundColor DarkGray
    } else {
        # 二进制/媒体按扩展名排除，避免把内容当文本读导致乱码或卡顿
        $binaryExt = @(
            '.png', '.jpg', '.jpeg', '.gif', '.webp', '.ico', '.bmp', '.tif', '.tiff',
            '.pdf', '.zip', '.7z', '.gz', '.tar', '.mp4', '.mov', '.mkv', '.webm', '.ogv', '.avi',
            '.ogg', '.mp3', '.m4a', '.wav', '.flac',
            '.glb', '.gltf', '.blend', '.blend1', '.fbx', '.obj',
            '.ttf', '.otf', '.woff', '.woff2', '.exe', '.dll', '.so', '.dylib', '.pyc', '.whl',
            '.xlsx', '.xls', '.docx', '.pptx', '.bin', '.pkl', '.npz', '.npy'
        )
        # 生成物与依赖目录不参与扫描（_build 已 gitignore，CI 里也不存在）
        $skipDirPattern = '\\(\.git|\.hg|\.svn|node_modules|_build|\.venv|venv|__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache|\.godot)(\\|$)'

        # 优先用 git 清单：已跟踪 + 未跟踪但未被忽略（这样「刚写好还没 add」的文件也会被扫到，
        # 否则本地自查会漏检）；已忽略的产物（_build、.godot 等）天然排除。没有 git 再回退递归。
        $candidates = @()
        $gitCmd = Get-Command git -ErrorAction SilentlyContinue
        # 子目录仓（如单仓下的 production/）没有自己的 .git，但仍处于父仓工作树内，
        # 用 rev-parse 判定，比 Test-Path '.git' 可靠。
        $inGit = $false
        if ($gitCmd) {
            & $gitCmd.Source -C $RepoRoot rev-parse --is-inside-work-tree 2>$null | Out-Null
            $inGit = ($LASTEXITCODE -eq 0)
        }
        if ($inGit) {
            $tracked = & $gitCmd.Source -C $RepoRoot ls-files --cached --others --exclude-standard 2>$null
            if ($LASTEXITCODE -eq 0 -and $tracked) {
                $candidates = @($tracked |
                        Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
                        ForEach-Object { Join-Path $RepoRoot ($_ -replace '/', '\') })
            }
        }
        if ($candidates.Count -eq 0) {
            # 回退分支返回 FileInfo，统一取 FullName，避免下游 .Substring() 报
            # "FileInfo does not contain a method named 'Substring'"
            $candidates = @(Get-ChildItem -LiteralPath $RepoRoot -Recurse -File -ErrorAction SilentlyContinue |
                    Where-Object { $_.FullName -notmatch $skipDirPattern } |
                    ForEach-Object { $_.FullName })
        }

        foreach ($rule in $refRules) {
            $ruleId = if ($rule.PSObject.Properties.Name -contains 'id') { [string]$rule.id } else { '<未命名规则>' }
            $ruleVerdict = if (($rule.PSObject.Properties.Name -contains 'verdict') -and $rule.verdict) { [string]$rule.verdict } else { 'BLOCK' }
            $patterns = if (($rule.PSObject.Properties.Name -contains 'patterns') -and $rule.patterns) { @($rule.patterns) } else { @($ruleId) }
            # allowPaths：允许出现的路径前缀。至少要放过策略文件与脚本自身，
            # 否则规则连同「规则文本」会互相命中而死循环。
            # 判定：relPath 与条目完全相同，或位于该目录之下（条目可指向单文件或整个目录）。
            $allows = @()
            if (($rule.PSObject.Properties.Name -contains 'allowPaths') -and $rule.allowPaths) {
                $allows = @($rule.allowPaths | ForEach-Object { ([string]$_ -replace '\\', '/').TrimEnd('/') })
            }

            $hits = [System.Collections.Generic.List[string]]::new()
            $scanned = 0

            foreach ($f in $candidates) {
                $fPath = [string]$f
                if (-not (Test-Path -LiteralPath $fPath)) { continue }
                if ($binaryExt -contains ([System.IO.Path]::GetExtension($fPath).ToLowerInvariant())) { continue }

                $relPath = ($fPath.Substring($RepoRoot.Length).TrimStart('\', '/') -replace '\\', '/')
                $isAllowed = $false
                foreach ($a in $allows) {
                    if ($relPath.Equals($a, [System.StringComparison]::OrdinalIgnoreCase) -or
                        $relPath.StartsWith($a + '/', [System.StringComparison]::OrdinalIgnoreCase)) {
                        $isAllowed = $true
                        break
                    }
                }
                if ($isAllowed) { continue }

                try {
                    $lines = Get-Content -LiteralPath $f -Encoding UTF8 -ErrorAction Stop
                } catch {
                    continue
                }
                $scanned++

                $ln = 0
                foreach ($line in $lines) {
                    $ln++
                    foreach ($pat in $patterns) {
                        if ($line.IndexOf([string]$pat, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
                            $hits.Add(("{0}:{1}" -f $relPath, $ln))
                            break
                        }
                    }
                }
            }

            if ($hits.Count -gt 0) {
                $shown = (@($hits | Select-Object -First 8) -join ', ')
                if ($hits.Count -gt 8) { $shown += (" 等共 {0} 处" -f $hits.Count) }
                $items.Add([pscustomobject]@{
                        Kind    = 'ref'
                        Name    = $ruleId
                        Spec    = ''
                        License = '<禁用引用>'
                        Verdict = $ruleVerdict
                        Family  = 'forbidden'
                        Scope   = 'repo'
                        Note    = ("命中：{0}" -f $shown)
                    })
            } else {
                $items.Add([pscustomobject]@{
                        Kind    = 'ref'
                        Name    = $ruleId
                        Spec    = ''
                        License = '<禁用引用>'
                        Verdict = 'ALLOW'
                        Family  = 'forbidden'
                        Scope   = ("repo({0} 个文本文件)" -f $scanned)
                        Note    = '未发现引用'
                    })
            }
        }
    }
}

# ───────────────────────────── 汇总判定 ─────────────────────────────
$blockItems = @($items | Where-Object { $_.Verdict -eq 'BLOCK' })
$warnItems = @($items | Where-Object { $_.Verdict -eq 'WARN' })
$unknownItems = @($items | Where-Object { $_.Verdict -eq 'UNKNOWN' })

# UNKNOWN 默认阻断；-AllowUnknown 时降级为 WARN
if ($unknownItems.Count -gt 0) {
    foreach ($u in $unknownItems) {
        if ($AllowUnknown) {
            $u.Verdict = 'WARN'
            $u.Note = ($u.Note + ' / 许可未登记，已按 -AllowUnknown 放行').Trim(' ', '/')
        } else {
            $u.Verdict = 'BLOCK'
            $u.Note = ($u.Note + ' / 许可未登记，请在 license-policy.json 补登记').Trim(' ', '/')
        }
    }
    $blockItems = @($items | Where-Object { $_.Verdict -eq 'BLOCK' })
    $warnItems = @($items | Where-Object { $_.Verdict -eq 'WARN' })
}

# ───────────────────────────── 输出 ─────────────────────────────
Write-Host ""
Write-Host "许可清单：" -ForegroundColor Cyan
$order = @{ 'BLOCK' = 0; 'WARN' = 1; 'UNKNOWN' = 2; 'ALLOW' = 3 }
$sortedItems = $items | Sort-Object @{ Expression = { $order[$_.Verdict] } }, Kind, Name
$sortedItems |
    Select-Object @{ n = '类别'; e = { $_.Kind } },
                  @{ n = '名称'; e = { $_.Name } },
                  @{ n = '版本'; e = { $_.Spec } },
                  @{ n = '许可'; e = { $_.License } },
                  @{ n = '族'; e = { $_.Family } },
                  @{ n = '判定'; e = { $_.Verdict } },
                  @{ n = '来源/备注'; e = { ($_.Scope + ' ' + $_.Note).Trim() } } |
    Format-Table -AutoSize -Wrap | Out-String -Width 200 | Write-Host

# ───────────────────────────── JSON 报告（门禁证据） ─────────────────────────────
if (-not $NoReport) {
    $reportDir = Split-Path -Parent $ReportPath
    if (-not (Test-Path -LiteralPath $reportDir)) {
        New-Item -ItemType Directory -Path $reportDir -Force | Out-Null
    }
    $report = [ordered]@{
        gate        = 'license'
        generated   = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
        repo        = $RepoRoot
        strict      = [bool]$Strict
        allowUnknown = [bool]$AllowUnknown
        summary     = [ordered]@{
            total   = $items.Count
            block   = @($items | Where-Object { $_.Verdict -eq 'BLOCK' }).Count
            warn    = @($items | Where-Object { $_.Verdict -eq 'WARN' }).Count
            allow   = @($items | Where-Object { $_.Verdict -eq 'ALLOW' }).Count
            refs    = @($items | Where-Object { $_.Kind -eq 'ref' }).Count
        }
        items       = $items
    }
    ($report | ConvertTo-Json -Depth 6) | Set-Content -LiteralPath $ReportPath -Encoding UTF8
    Write-Host "报告已写入：$ReportPath" -ForegroundColor DarkGray
}

# ───────────────────────────── 结论 ─────────────────────────────
Write-Host ""
$failed = $false

if ($blockItems.Count -gt 0) {
    $failed = $true
    Write-Host "[FAIL] 命中许可黑名单 / 未登记 / 未披露：" -ForegroundColor Red
    foreach ($b in $blockItems) {
        Write-Host ("  × {0}  {1}  [{2}]  {3}" -f $b.Kind, $b.Name, $b.License, $b.Note) -ForegroundColor Red
    }
}

if ($warnItems.Count -gt 0) {
    $color = if ($Strict) { 'Red' } else { 'Yellow' }
    Write-Host ("[{0}] 弱传染 / 待复核许可（{1} 项）：" -f ($(if ($Strict) { 'FAIL' } else { 'WARN' })), $warnItems.Count) -ForegroundColor $color
    foreach ($w in $warnItems) {
        Write-Host ("  ! {0}  {1}  [{2}]  {3}" -f $w.Kind, $w.Name, $w.License, $w.Note) -ForegroundColor $color
    }
    if ($Strict) { $failed = $true }
}

if ($failed) {
    Write-Host ""
    Write-Host "许可门禁未通过：修策略或替换依赖后重跑。禁止用 --no-verify 绕过。" -ForegroundColor Red
    Write-Host ""
    exit 1
}

Write-Host ("[PASS] 许可门禁通过（共 {0} 项，WARN {1} 项）" -f $items.Count, $warnItems.Count) -ForegroundColor Green
Write-Host ""
exit 0
