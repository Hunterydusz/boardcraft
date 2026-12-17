"""公开边界检查（编排层门禁 AG5）。

把 `.publicignore` 与 Git 跟踪文件对齐，回答一个问题：
**将来若要对外发布这个仓库，每个文件是不是被显式允许公开的？**

三条设计原则：

1. **fail-closed**：没有登记的文件不是「默认公开」，而是 `UNCLASSIFIED` 并直接失败。
   新增文件必须先想清楚归属，再改 `.publicignore`。
2. **安全优先**：优先级恒为 `SECRET > INTERNAL > PUBLIC`，与 `.publicignore` 里的行序无关，
   避免有人把 `SECRET` 行写到后面就被 `PUBLIC  docs/**` 之类的大规则盖掉。
3. **只管可见性，不管许可**：`PUBLIC` 只表示「允许被看见」，授权条款由各目录 LICENSE 决定，
   见 BC-DEC-ORC-008。本脚本不判断许可证是否兼容。

额外做一次**引用泄漏扫描**：PUBLIC 的文档里如果写着 INTERNAL / SECRET 的路径，
公开出去就等于把内部文件名一起暴露。SECRET 命中即失败，INTERNAL 命中只告警。

用法：
    python scripts/check-public-boundary.py                # 检查 + 摘要
    python scripts/check-public-boundary.py --list INTERNAL  # 列出某一档的文件
    python scripts/check-public-boundary.py --json          # 机器可读输出
    python scripts/check-public-boundary.py --strict        # 告警也算失败（发布前用）

退出码：0 通过；1 存在 UNCLASSIFIED、规则文件缺失，或 SECRET 引用泄漏。
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Tuple

# Windows 控制台代码页不一定是 UTF-8（GitHub windows-latest 是 cp1252），
# 输出中文文件名会 UnicodeEncodeError，这里统一改 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

CLASSES = ("SECRET", "INTERNAL", "PUBLIC")   # 顺序即优先级，前者覆盖后者
MANIFEST = ".publicignore"
TEXT_SUFFIXES = {".md", ".txt", ".json", ".yml", ".yaml", ".html", ".py", ".ps1"}


def repo_root() -> Path:
    """以 git 工作区根为准，不猜路径。"""
    out = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, encoding="utf-8",
    )
    if out.returncode != 0:
        sys.exit("不在 Git 工作区内，无法确定仓库根。")
    return Path(out.stdout.strip())


def tracked_files(root: Path) -> List[str]:
    """取全部被跟踪文件。用 -z 拿到原始字节，避免中文名被 quote 转义。"""
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, capture_output=True,
    )
    if out.returncode != 0:
        sys.exit("git ls-files 失败。")
    raw = out.stdout.split(b"\0")
    return [b.decode("utf-8") for b in raw if b]


def parse_manifest(path: Path) -> List[Tuple[str, str]]:
    """解析 .publicignore，返回 [(class, pattern)]；不带子目录，故不用纯 pattern 规则。"""
    rules: List[Tuple[str, str]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(None, 1)
        if len(parts) != 2:
            sys.exit(f"{MANIFEST}:{lineno} 格式错误，应为「<CLASS> <glob>」：{line!r}")
        cls, glob = parts[0].upper(), parts[1].strip()
        if cls not in CLASSES:
            sys.exit(f"{MANIFEST}:{lineno} 未知分类 {cls!r}，只能是 {CLASSES}")
        rules.append((cls, glob))
    return rules


def glob_match(path: str, pattern: str) -> bool:
    """`dir/**` 按前缀匹配；其余交给 fnmatch。"""
    if pattern.endswith("/**"):
        prefix = pattern[:-2]          # 保留结尾的 '/'
        return path == pattern[:-3] or path.startswith(prefix)
    return fnmatch.fnmatchcase(path, pattern)


def classify(path: str, rules: List[Tuple[str, str]]) -> str:
    """按优先级归类；没有命中任何规则时返回 UNCLASSIFIED。"""
    for cls in CLASSES:                # SECRET -> INTERNAL -> PUBLIC
        for rule_cls, glob in rules:
            if rule_cls == cls and glob_match(path, glob):
                return cls
    return "UNCLASSIFIED"


def scan_leaks(root: Path, files: List[str], classes: Dict[str, str],
               bucket: str) -> List[Tuple[str, str]]:
    """在 PUBLIC 的文本文件里找对 `bucket` 档路径的引用。

    只匹配**带目录的路径**（含 `/`）：`AGENTS.md`、`README.md` 这类裸文件名
    在任何文档里都会正常出现，按子串匹配会全是噪声。SECRET 例外——
    机密文件数量极少、风险极高，宁可误报也不漏报。
    """
    targets = [
        p for p, c in classes.items()
        if c == bucket and (bucket == "SECRET" or "/" in p)
    ]
    if not targets:
        return []
    hits: List[Tuple[str, str]] = []
    for f in files:
        if classes.get(f) != "PUBLIC":
            continue
        if Path(f).suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = (root / f).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for t in targets:
            if t in text:
                hits.append((f, t))
    return hits


def human(n: int) -> str:
    return f"{n / 1024:.0f} KB" if n >= 1024 else f"{n} B"


def main() -> int:
    ap = argparse.ArgumentParser(description="公开边界检查（AG5）")
    ap.add_argument("--list", metavar="CLASS", choices=list(CLASSES) + ["UNCLASSIFIED"])
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--strict", action="store_true", help="INTERNAL 引用泄漏也算失败")
    args = ap.parse_args()

    root = repo_root()
    manifest = root / MANIFEST
    if not manifest.is_file():
        print(f"[ERROR] 缺少 {MANIFEST}", file=sys.stderr)
        return 1

    rules = parse_manifest(manifest)
    files = tracked_files(root)
    classes = {f: classify(f, rules) for f in files}

    counts = Counter(classes.values())
    sizes: Dict[str, int] = defaultdict(int)
    for f in files:
        try:
            sizes[classes[f]] += (root / f).stat().st_size
        except OSError:
            pass

    unclassified = [f for f, c in classes.items() if c == "UNCLASSIFIED"]
    secret_leaks = scan_leaks(root, files, classes, "SECRET")
    internal_leaks = scan_leaks(root, files, classes, "INTERNAL")

    if args.list:
        want = args.list.upper()
        for f in sorted(x for x, c in classes.items() if c == want):
            print(f)
        return 0

    if args.json:
        print(json.dumps({
            "tracked": len(files),
            "counts": dict(counts),
            "sizes": dict(sizes),
            "unclassified": sorted(unclassified),
            "secret_leaks": secret_leaks,
            "internal_leaks": internal_leaks,
        }, ensure_ascii=False, indent=2))
    else:
        print(f"[public-boundary] {MANIFEST}：{len(rules)} 条规则，跟踪文件 {len(files)} 个")
        for cls in CLASSES:
            print(f"  {cls:<12} {counts.get(cls, 0):>4} 个  {human(sizes.get(cls, 0)):>9}")
        n_un = counts.get("UNCLASSIFIED", 0)
        print(f"  {'UNCLASSIFIED':<12} {n_un:>4} 个  {human(sizes.get('UNCLASSIFIED', 0)):>9}")
        print(f"  合计 PUBLIC 产物约 {human(sizes.get('PUBLIC', 0))}（仅按工作树文件大小估算）")

        if unclassified:
            print(f"\n[FAIL] {len(unclassified)} 个文件未登记，必须先归入 PUBLIC/INTERNAL/SECRET：")
            for f in sorted(unclassified)[:20]:
                print(f"  - {f}")
            if len(unclassified) > 20:
                print(f"  …… 另有 {len(unclassified) - 20} 个，用 --list UNCLASSIFIED 查看全部")

        if secret_leaks:
            print(f"\n[FAIL] PUBLIC 文件引用了 SECRET 路径（{len(secret_leaks)} 处）：")
            for src, tgt in secret_leaks[:10]:
                print(f"  - {src}  →  {tgt}")

        if internal_leaks:
            print(f"\n[WARN] PUBLIC 文件引用了 INTERNAL 路径（{len(internal_leaks)} 处），"
                  f"公开前需改写为不含内部路径的表述：")
            for src, tgt in internal_leaks[:8]:
                print(f"  - {src}  →  {tgt}")
            if len(internal_leaks) > 8:
                print(f"  …… 另有 {len(internal_leaks) - 8} 处")

    failed = bool(unclassified) or bool(secret_leaks) or (args.strict and bool(internal_leaks))
    if not args.json:
        print("\n[gate] " + ("FAIL" if failed else "PASS"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
