"""``bc`` 入口引导层与仓库根探测的行为测试。

覆盖三件事（都是「发布化」改造引入的新行为，必须有反证）：

1. ``bc_bootstrap.find_workspace_root`` 能从**子目录**向上找到工作区根；
2. ``BOARDCRAFT_ROOT`` 显式指定时以它为准，指向非工作区时必须返回 ``None``（不瞎猜）；
3. ``config.ROOT`` 在「脚本在 A 处、当前目录在 B 处」时优先认**当前目录**——
   这正是 pip 安装后 `bc` 能在任意工作区里工作的前提。
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_bootstrap():
    """按文件路径加载根目录的 ``bc_bootstrap.py``（它不在包内、也不在 scripts/ 下）。"""
    spec = importlib.util.spec_from_file_location("bc_bootstrap", REPO_ROOT / "bc_bootstrap.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _make_workspace(base: Path) -> Path:
    """造一个最小工作区：``cards/`` + ``scripts/boardcraft.py``。"""
    (base / "cards").mkdir(parents=True)
    (base / "scripts").mkdir(parents=True)
    (base / "scripts" / "boardcraft.py").write_text("", encoding="utf-8")
    return base


def test_find_workspace_root_from_subdir(tmp_path, monkeypatch):
    bootstrap = _load_bootstrap()
    root = _make_workspace(tmp_path / "ws")
    sub = root / "cards" / "topics"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    monkeypatch.delenv("BOARDCRAFT_ROOT", raising=False)
    assert bootstrap.find_workspace_root() == root.resolve()


def test_find_workspace_root_returns_none_outside_workspace(tmp_path, monkeypatch):
    bootstrap = _load_bootstrap()
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.chdir(plain)
    monkeypatch.delenv("BOARDCRAFT_ROOT", raising=False)
    assert bootstrap.find_workspace_root() is None


def test_env_root_wins_over_cwd(tmp_path, monkeypatch):
    bootstrap = _load_bootstrap()
    ws = _make_workspace(tmp_path / "ws_env")
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    monkeypatch.setenv("BOARDCRAFT_ROOT", str(ws))
    assert bootstrap.find_workspace_root() == ws.resolve()


def test_env_root_pointing_nowhere_returns_none(tmp_path, monkeypatch):
    """显式指定了非工作区路径时必须返回 None，而不是悄悄回退到 CWD。"""
    bootstrap = _load_bootstrap()
    ws = _make_workspace(tmp_path / "ws_cwd")
    monkeypatch.chdir(ws)
    monkeypatch.setenv("BOARDCRAFT_ROOT", str(tmp_path / "nope"))
    assert bootstrap.find_workspace_root() is None


def test_config_root_prefers_cwd_over_script_location(tmp_path):
    """脚本位于本仓库、CWD 在另一个工作区时，``config.ROOT`` 必须跟着 CWD 走。"""
    ws = _make_workspace(tmp_path / "ws_other")
    code = "import config; print(config.ROOT)"
    env = dict(os.environ)
    env.pop("BOARDCRAFT_ROOT", None)
    env["PYTHONPATH"] = str(REPO_ROOT / "scripts")
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ws),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    assert Path(proc.stdout.strip()).resolve() == ws.resolve()


def test_config_root_defaults_to_repo_when_cwd_is_repo(monkeypatch):
    """源码态回归保护：仓库根目录下运行时 ROOT 仍等于仓库根。"""
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.delenv("BOARDCRAFT_ROOT", raising=False)
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import config

        assert Path(config.ROOT).resolve() == REPO_ROOT
    finally:
        sys.path.remove(str(REPO_ROOT / "scripts"))
        sys.modules.pop("config", None)


@pytest.mark.parametrize("entry", ["boardcraft.py", "bc_entry.py"])
def test_entry_modules_exist(entry: str):
    """两个入口文件必须都在，``bc`` 引导层依赖它们。"""
    assert (REPO_ROOT / "scripts" / entry).is_file()