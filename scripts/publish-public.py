#!/usr/bin/env python3
"""publish-public.py — 从主仓导出 PUBLIC 子集，生成可独立发布的公开仓。

为什么需要它
------------
GitHub 上的公开仓库只能包含 `.publicignore` 判为 PUBLIC 的文件。但主仓的提交
历史里带着 INTERNAL / SECRET 文件的内容，`git log -p` 就能翻出来，所以**不能**
直接 subtree split 或整仓改 public。唯一安全的做法是"干净快照"：

    主仓 HEAD  →  git archive  →  按 PUBLIC 清单过滤  →  公开仓首次提交

公开仓的历史从这份快照开始，与主仓历史完全无关。

用法
----
    # 只导出到本地，不碰远端（推荐先跑这个，人工看一遍）
    python scripts/publish-public.py --out E:\\Workshop\\boardcraft-public

    # 导出并推送
    python scripts/publish-public.py --out E:\\Workshop\\boardcraft-public \\
        --remote https://github.com/<owner>/boardcraft.git --push

退出码
------
    0  成功（或无变化）
    1  前置校验失败：边界未清零 / 有 INTERNAL 引用告警
    2  目标目录不安全：已存在且不是本脚本创建的
    3  git 操作失败
"""

from __future__ import annotations

import argparse
import io
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PUBLIC_CI = """name: public-ci

# 公开仓专用的轻量 CI。
# 刻意不含 production-gate / orchestrator-gate：那两个为"全量私有仓"设计，
# 依赖 manifests/、raw/、cards/ 与 .publicignore，在公开集下必然失败。
# 这里跑三类无论如何都应当成立的事：
#   1. 静态检查——没有语法错、未定义名、未使用的导入（ruff E9+F）
#   2. 生产线单测——依赖私有素材的用例由 tests/_support.py 的
#      @requires_private_data 自动 skip，而不是靠"少跑几条"维持绿色
#   3. 校验引擎单测——repo-lint-mcp 的规则是纯函数，任何时候都该过

on:
  push:
    branches: [main]
  pull_request:
  workflow_dispatch:

env:
  PYTHONIOENCODING: utf-8
  PYTHONUTF8: "1"

jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5

      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: 安装 lint 依赖
        run: python -m pip install --quiet ruff

      - name: 静态检查（E9 语法错误 / F 未定义名与未用导入）
        run: python -m ruff check production scripts skills --select E9,F

      - name: 语法编译（全部 Python 源码）
        run: python -m compileall -q production/scripts production/skills skills scripts

      - name: 生产线单测（缺私有素材的用例自动 skip）
        working-directory: production
        run: python -m unittest discover -s tests -t .

      - name: 板书校验引擎单测
        working-directory: skills/repo-lint-mcp
        run: python -m unittest discover -s tests -v
"""

# 主仓里这两个 workflow 是为全量仓设计的，导出到公开仓后跑不通（缺私有数据），
# 留着会让公开仓一上来就红。替换成 public-ci.yml。
DROP_WORKFLOWS = ("production-gate.yml", "orchestrator-gate.yml")

MARKER = ".public-export"


README_TEMPLATE = """# BoardCraft

BoardCraft 是一套面向 CPA（注册会计师）考试内容生产的工具链：把考纲拆成考点，
生成结构化板书（`board.json`），再经校验、配音、渲染，产出可用于课堂的课件与视频。

本仓库是它的**公开部分**。

## 这里有什么

| 目录 | 内容 |
| --- | --- |
| `production/` | 生产线脚本、测试、模板与生产线技能包（六道门禁：lint / tests / skill / bot / rag / license） |
| `skills/` | 生产线各环节的 MCP 技能包（板书校验、考点本体读写等） |
| `bc-game-kit/` | 教学吉祥物的 Godot 4 与 Blender 建模管线 |
| `scripts/` | 仓级门禁与资产清单工具 |
| `.github/` | CI 工作流 |

## 这里没有什么

- **考点本体与公式数据**：`data/` 下的考纲切片、考点 JSON、公式注册表不在此仓库。
  这部分包含第三方教材内容，不在本仓库的授权范围内。
- **课件产物与商业材料**：生成的课件、视频、验证证据、产品计划与商业条款不在此仓库。
- **内部决策记录**：设计取舍的内部文档不在此仓库。

## 许可证

**代码**（`production/` 下的脚本与测试、`skills/`、`scripts/`、`bc-game-kit/` 的建模与导出工具）
采用 [Apache License 2.0](LICENSE-APACHE)。

**其余内容**（文档、模板、美术资产等）保留所有权利。

仓库根 `LICENSE` 写明分层口径；本仓库中不同子目录的授权可能不同，以该目录下的
`LICENSE` 为准。若某个目录没有单独的许可证文件，则以根 `LICENSE` 为准。

## 状态

开发中。接口、目录结构与产物格式都可能在版本间变化。

## 测试

公开仓的 CI（`public-ci`）只跑能在公开集下自洽的检查：

- 全部 Python 源码的语法编译
- `skills/repo-lint-mcp` 的单元测试（板书校验引擎，纯逻辑，不依赖外部数据）

生产线门禁（`production/scripts/check_all.py`）与 `repo-kp-mcp` 的测试**不在本仓运行**：
它们依赖考纲切片与考点数据，而 `data/`、`manifests/`、`raw/` 不在本仓库。
在公开仓里跑它们必然失败，这不是缺陷，是刻意划的边界。
"""


def run(cmd: list[str], cwd: Path = REPO) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True)


def fail(code: int, msg: str) -> None:
    sys.stderr.write(msg.rstrip() + "\n")
    sys.exit(code)


def public_paths() -> list[str]:
    """取 PUBLIC 清单。以 --strict 先跑一次校验，确保没有 INTERNAL 引用泄漏。"""
    checker = REPO / "scripts" / "check-public-boundary.py"

    strict = run([sys.executable, str(checker), "--strict"])
    if strict.returncode != 0:
        sys.stderr.write(strict.stdout.decode("utf-8", "replace"))
        sys.stderr.write(strict.stderr.decode("utf-8", "replace"))
        fail(1, "边界校验未通过（--strict）。公开前必须清零：见上方告警。")

    listed = run([sys.executable, str(checker), "--list", "PUBLIC"])
    if listed.returncode != 0:
        fail(1, "取 PUBLIC 清单失败。")

    paths = []
    for line in listed.stdout.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        paths.append(line.replace("\\", "/"))
    if not paths:
        fail(1, "PUBLIC 清单为空，拒绝发布。")
    return paths


def prepare_out(out: Path) -> None:
    """清理目标目录；不是本脚本创建的目录一律不动。"""
    if out.exists():
        if not out.is_dir():
            fail(2, f"{out} 已存在且不是目录。")
        if (out / MARKER).exists() or not any(out.iterdir()):
            for item in out.iterdir():
                if item.name == ".git":
                    continue
                if item.is_dir():
                    import shutil

                    shutil.rmtree(item)
                else:
                    item.unlink()
        else:
            fail(
                2,
                f"{out} 已存在、非空、且没有 {MARKER} 标记。\n"
                "为避免误删你的文件，这里不动它。请换一个空目录，或确认后手动清空。",
            )
    else:
        out.mkdir(parents=True, exist_ok=True)


def export(out: Path, paths: list[str]) -> dict:
    """用 git archive 取 HEAD 全树，按清单只落地 PUBLIC 文件。"""
    arc = run(["git", "archive", "--format=tar", "HEAD"])
    if arc.returncode != 0:
        fail(3, "git archive 失败：" + arc.stderr.decode("utf-8", "replace"))

    want = set(paths)
    written, size, seen = 0, 0, set()
    with tarfile.open(fileobj=io.BytesIO(arc.stdout)) as tf:
        for member in tf:
            if not member.isfile():
                continue
            # 注意：不能用 lstrip("./")——它按字符集剥离，会把 .github 的前导点也吃掉
            name = member.name
            if name.startswith("./"):
                name = name[2:]
            if name not in want:
                continue
            # 防路径穿越：解析后的目标必须仍在 out 目录内
            dest = (out / name).resolve()
            if not str(dest).startswith(str(out.resolve())):
                fail(3, f"拒绝可疑路径：{name}")
            fh = tf.extractfile(member)
            if fh is None:
                continue
            data = fh.read()
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            written += 1
            size += len(data)
            seen.add(name)

    missing = want - seen
    if missing:
        sys.stderr.write("警告：清单中以下文件在 HEAD 里找不到，已跳过：\n")
        for m in sorted(missing)[:10]:
            sys.stderr.write(f"  - {m}\n")
    return {"files": written, "bytes": size, "missing": len(missing)}


def write_support_files(out: Path) -> None:
    """补两个公开仓自己需要、但主仓里不是 PUBLIC 的文件。"""
    readme = out / "README.md"
    if not readme.exists():
        readme.write_text(README_TEMPLATE, encoding="utf-8", newline="\n")

    # Apache-2.0 全文：主仓 production/LICENSE 是全文，但整个 production/ 属 INTERNAL。
    # 许可证文本本身不含任何机密，复制一份到公开仓是 Apache-2.0 的随分发要求。
    src = REPO / "production" / "LICENSE"
    dest = out / "LICENSE-APACHE"
    if src.exists() and not dest.exists():
        text = src.read_text(encoding="utf-8", errors="replace")
        if "Apache License" in text and "Version 2.0" in text:
            dest.write_text(text, encoding="utf-8", newline="\n")
        else:
            sys.stderr.write("警告：production/LICENSE 不像 Apache-2.0 全文，未复制。\n")

    # workflow：删掉为全量仓设计的那两个，换成公开仓自己的
    wf = out / ".github" / "workflows"
    wf.mkdir(parents=True, exist_ok=True)
    for name in DROP_WORKFLOWS:
        p = wf / name
        if p.exists():
            p.unlink()
    (wf / "public-ci.yml").write_text(PUBLIC_CI, encoding="utf-8", newline="\n")


def git_commit(out: Path, message: str, source_commit: str, paths: int) -> str:
    if not (out / ".git").exists():
        r = run(["git", "init", "-b", "main"], cwd=out)
        if r.returncode != 0:
            fail(3, "git init 失败。")

    run(["git", "config", "user.name", "BoardCraft Publisher"], cwd=out)
    run(["git", "config", "user.email", "noreply@boardcraft.invalid"], cwd=out)
    run(["git", "config", "core.quotepath", "false"], cwd=out)

    marker = out / MARKER
    marker.write_text(
        f"source_commit={source_commit}\n"
        f"exported_at={datetime.now(timezone.utc).isoformat(timespec='seconds')}\n"
        f"public_files={paths}\n",
        encoding="utf-8",
        newline="\n",
    )

    run(["git", "add", "-A"], cwd=out)
    staged = run(["git", "diff", "--cached", "--quiet"], cwd=out)
    if staged.returncode == 0:
        head = run(["git", "rev-parse", "--short", "HEAD"], cwd=out)
        return f"无变化（HEAD {head.stdout.decode().strip()}）"

    r = run(["git", "commit", "-m", message], cwd=out)
    if r.returncode != 0:
        fail(3, "git commit 失败：" + r.stderr.decode("utf-8", "replace"))
    head = run(["git", "rev-parse", "--short", "HEAD"], cwd=out)
    return head.stdout.decode().strip()


def main() -> None:
    ap = argparse.ArgumentParser(description="导出 PUBLIC 子集为独立公开仓")
    ap.add_argument("--out", required=True, help="导出目录（建议在主仓之外的空目录）")
    ap.add_argument("--remote", default="", help="公开仓远端 URL；不给则只在本地生成")
    ap.add_argument("--push", action="store_true", help="导出后推送到 --remote")
    ap.add_argument("--message", default="", help="提交信息；默认带源提交号")
    args = ap.parse_args()

    out = Path(args.out).resolve()
    if str(out).startswith(str(REPO.resolve())):
        fail(2, "导出目录不能位于主仓内部——那会让 git 把公开副本当工作区文件跟踪。")

    src = run(["git", "rev-parse", "--short", "HEAD"])
    if src.returncode != 0:
        fail(3, "取主仓 HEAD 失败。")
    source_commit = src.stdout.decode().strip()

    print("[1/5] 校验公开边界（--strict）")
    paths = public_paths()
    print(f"      PUBLIC 文件 {len(paths)} 个")

    print(f"[2/5] 准备输出目录 {out}")
    prepare_out(out)

    print(f"[3/5] 从 HEAD {source_commit} 导出")
    stat = export(out, paths)
    print(f"      落地 {stat['files']} 个文件，{stat['bytes'] / 1024:.1f} KB")

    print("[4/5] 补公开仓自有文件")
    write_support_files(out)

    message = args.message or f"snapshot: 从主仓 {source_commit} 导出公开子集"
    print("[5/5] 提交")
    head = git_commit(out, message, source_commit, len(paths))
    print(f"      公开仓 HEAD {head}")

    if args.push:
        if not args.remote:
            fail(2, "给了 --push 但没给 --remote。")
        remotes = run(["git", "remote"], cwd=out).stdout.decode().split()
        if "origin" in remotes:
            run(["git", "remote", "set-url", "origin", args.remote], cwd=out)
        else:
            run(["git", "remote", "add", "origin", args.remote], cwd=out)
        # 公开仓是"快照仓"：每次导出都在空目录里 git init 后单次提交，历史互不相干，
        # 因此对远端永远是覆盖关系，只能 --force。这也意味着公开仓不承接 PR——
        # 它的唯一上游是主仓，任何修改都应回到主仓再重新导出。
        p = run(["git", "push", "--force", "-u", "origin", "main"], cwd=out)
        if p.returncode != 0:
            sys.stderr.write(p.stderr.decode("utf-8", "replace"))
            fail(3, "推送失败。")
        print("      已推送 origin/main")
    else:
        print("      未推送（未给 --push）。人工检查后加 --remote <url> --push 再跑一次。")


if __name__ == "__main__":
    main()
