"""成片审批脚本测试：哈希核对、留痕字段、撤销、拒签。"""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import export_approve


def _write_case(tmp: Path, artifact_bytes: bytes = b"video-bytes", board_sha: str = "b" * 64,
                tamper_registry: bool = False) -> Path:
    """造一份 mp4 + 同名 .mp4.json 登记，返回登记路径。"""
    board = tmp / "boards" / "demo.json"
    board.parent.mkdir(parents=True, exist_ok=True)
    board.write_text(json.dumps({"meta": {"title": "演示板"}}, ensure_ascii=False), encoding="utf-8")
    real_board_sha = hashlib.sha256(board.read_bytes()).hexdigest()

    mp4 = tmp / "exports" / "演示板.mp4"
    mp4.parent.mkdir(parents=True, exist_ok=True)
    mp4.write_bytes(artifact_bytes)
    sha = hashlib.sha256(artifact_bytes).hexdigest()

    reg = {
        "schema": "boardcraft-mp4-export/v1",
        "board": "boards/demo.json",
        "board_sha256": real_board_sha if not tamper_registry else "f" * 64,
        "mp4": mp4.name,
        "mp4_sha256": sha,
        "mp4_bytes": len(artifact_bytes),
        "generated": "2026-12-15",
    }
    reg_path = tmp / "exports" / "演示板.mp4.json"
    reg_path.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
    return reg_path


class TestApprove(unittest.TestCase):
    def _run(self, tmp: Path, args):
        with mock.patch.object(export_approve, "EXPORTS_DIR", tmp / "exports"), \
                mock.patch.object(export_approve.common, "ROOT", tmp), \
                mock.patch.object(sys, "argv", ["export_approve.py", *args]):
            try:
                export_approve.main()
            except SystemExit as exc:
                return exc.code
        return 0

    def test_哈希一致才盖章并留痕(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            reg_path = _write_case(tmp)
            code = self._run(tmp, ["演示板", "--reviewer", "杜璞"])
            reg = json.loads(reg_path.read_text(encoding="utf-8"))
        self.assertEqual(0, code)
        self.assertTrue(reg["approved"])
        self.assertEqual("杜璞", reg["approved_by"])
        self.assertIn("approved_at", reg)
        self.assertEqual(reg["mp4_sha256"], reg["approved_sha256"])

    def test_产物被改动时拒签(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            reg_path = _write_case(tmp)
            (tmp / "exports" / "演示板.mp4").write_bytes(b"tampered")
            code = self._run(tmp, ["演示板", "--reviewer", "杜璞"])
            reg = json.loads(reg_path.read_text(encoding="utf-8"))
        self.assertEqual(2, code)
        self.assertFalse(reg.get("approved", False))

    def test_板书已改判产物过期拒签(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            reg_path = _write_case(tmp, tamper_registry=True)
            code = self._run(tmp, ["演示板", "--reviewer", "杜璞"])
            reg = json.loads(reg_path.read_text(encoding="utf-8"))
        self.assertEqual(2, code)
        self.assertFalse(reg.get("approved", False))

    def test_缺审核人拒绝执行(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            reg_path = _write_case(tmp)
            with self.assertRaises(SystemExit) as ctx:
                with mock.patch.object(export_approve, "EXPORTS_DIR", tmp / "exports"), \
                        mock.patch.object(export_approve.common, "ROOT", tmp), \
                        mock.patch.object(sys, "argv", ["export_approve.py", "演示板"]):
                    export_approve.main()
            reg = json.loads(reg_path.read_text(encoding="utf-8"))
        self.assertNotEqual(0, ctx.exception.code)
        self.assertFalse(reg.get("approved", False))

    def test_撤销清空审批字段(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            reg_path = _write_case(tmp)
            self._run(tmp, ["演示板", "--reviewer", "杜璞"])
            code = self._run(tmp, ["演示板", "--revoke"])
            reg = json.loads(reg_path.read_text(encoding="utf-8"))
        self.assertEqual(0, code)
        for key in ("approved", "approved_by", "approved_at", "approved_sha256"):
            self.assertNotIn(key, reg)

    def test_列表区分已批准与未批准(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            _write_case(tmp)
            with mock.patch.object(export_approve, "EXPORTS_DIR", tmp / "exports"), \
                    mock.patch.object(export_approve.common, "ROOT", tmp), \
                    mock.patch("builtins.print") as fake_print:
                code = export_approve.list_status(tmp / "exports")
            out = "".join(str(c.args[0]) for c in fake_print.call_args_list if c.args)
        self.assertEqual(0, code)
        self.assertIn("未批准", out)


if __name__ == "__main__":
    unittest.main()
