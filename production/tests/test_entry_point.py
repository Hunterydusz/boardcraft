"""``bc`` 入口引导层与仓库根探测的行为测试。

覆盖三件事（都是「发布化」改造引入的新行为，必须有反证）：

1. ``bc_bootstrap.find_workspace_root`` 能从**子目录**向上找到工作区根；
2. ``BOARDCRAFT_ROOT`` 显式指定时以它为准，指向非工作区时必须返回 ``None``（不瞎猜）；
3. ``config.ROOT`` 在「脚本在 A 处、当前目录在 B 处」时优先认**当前目录**——
   这正是 pip 安装后 ``bc`` 能在任意工作区里工作的前提。

用 ``unittest`` 而非 ``pytest`` 写法：``python -m unittest discover`` 能直接执行，
不必为测试额外引入第三方依赖；原 pytest 版本在 discover 下只会被 import、不会执行。
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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


class _WorkspaceCase(unittest.TestCase):
    """统一管理临时目录、CWD 与 ``BOARDCRAFT_ROOT`` 的还原。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._cwd = Path.cwd()
        self._had_root = os.environ.pop("BOARDCRAFT_ROOT", None)
        self.bootstrap = _load_bootstrap()

    def tearDown(self):
        os.chdir(self._cwd)
        os.environ.pop("BOARDCRAFT_ROOT", None)
        if self._had_root is not None:
            os.environ["BOARDCRAFT_ROOT"] = self._had_root
        self._tmp.cleanup()


class TestBootstrapRoot(_WorkspaceCase):
    def test_find_workspace_root_from_subdir(self):
        root = _make_workspace(self.tmp / "ws")
        sub = root / "cards" / "topics"
        sub.mkdir(parents=True)
        os.chdir(sub)
        self.assertEqual(self.bootstrap.find_workspace_root(), root.resolve())

    def test_find_workspace_root_returns_none_outside_workspace(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        os.chdir(plain)
        self.assertIsNone(self.bootstrap.find_workspace_root())

    def test_env_root_wins_over_cwd(self):
        ws = _make_workspace(self.tmp / "ws_env")
        other = self.tmp / "other"
        other.mkdir()
        os.chdir(other)
        os.environ["BOARDCRAFT_ROOT"] = str(ws)
        self.assertEqual(self.bootstrap.find_workspace_root(), ws.resolve())

    def test_env_root_pointing_nowhere_returns_none(self):
        """显式指定了非工作区路径时必须返回 None，而不是悄悄回退到 CWD。"""
        ws = _make_workspace(self.tmp / "ws_cwd")
        os.chdir(ws)
        os.environ["BOARDCRAFT_ROOT"] = str(self.tmp / "nope")
        self.assertIsNone(self.bootstrap.find_workspace_root())


class TestConfigRoot(_WorkspaceCase):
    def test_config_root_prefers_cwd_over_script_location(self):
        """脚本位于本仓库、CWD 在另一个工作区时，``config.ROOT`` 必须跟着 CWD 走。"""
        ws = _make_workspace(self.tmp / "ws_other")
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
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(Path(proc.stdout.strip()).resolve(), ws.resolve())

    def test_config_root_defaults_to_repo_when_cwd_is_repo(self):
        """源码态回归保护：仓库根目录下运行时 ROOT 仍等于仓库根。"""
        os.chdir(REPO_ROOT)
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        try:
            import config

            self.assertEqual(Path(config.ROOT).resolve(), REPO_ROOT)
        finally:
            sys.path.remove(str(REPO_ROOT / "scripts"))
            sys.modules.pop("config", None)


class TestEntryModules(unittest.TestCase):
    def test_entry_modules_exist(self):
        """两个入口文件必须都在，``bc`` 引导层依赖它们。"""
        for entry in ("boardcraft.py", "bc_entry.py"):
            with self.subTest(entry=entry):
                self.assertTrue((REPO_ROOT / "scripts" / entry).is_file(), entry)


if __name__ == "__main__":
    unittest.main()
