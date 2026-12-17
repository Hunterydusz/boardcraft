"""统一聚合入口（boardcraft.py）路由映射单元测试。

只校验命令映射完整、模块可导入且带 main；不实际触发各子命令的写盘流程。
"""

import importlib
import sys
import unittest

import boardcraft
import deps


class TestCommandMapping(unittest.TestCase):
    def test_all_mapped_modules_importable(self):
        for command, module_name in boardcraft.COMMANDS.items():
            module = importlib.import_module(module_name)
            self.assertTrue(hasattr(module, "main"), f"{command} → {module_name} 缺 main()")

    def test_command_names_unique_and_nonempty(self):
        names = list(boardcraft.COMMANDS)
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(names)

    def test_deps_groups_reference_constants(self):
        # deps 内置分组应与 deps 模块阶段常量一致
        self.assertEqual(deps.RENDER_DEPS, ("manim", "ffmpeg", "ffprobe"))
        self.assertIn("edge_tts", deps.AUDIO_DEPS)
        self.assertIn("ffmpeg", deps.COMPOSE_DEPS)

    def test_unknown_command_exits_nonzero(self):
        old_argv = sys.argv
        sys.argv = ["boardcraft.py", "no-such-command"]
        try:
            with self.assertRaises(SystemExit) as ctx:
                boardcraft.main()
            # parser.error 退出码为 2
            self.assertEqual(ctx.exception.code, 2)
        finally:
            sys.argv = old_argv

    def test_no_command_prints_help_without_exit(self):
        old_argv = sys.argv
        sys.argv = ["boardcraft.py"]
        try:
            boardcraft.main()  # 无命令走 _print_help，不抛 SystemExit
        finally:
            sys.argv = old_argv


if __name__ == "__main__":
    unittest.main()
