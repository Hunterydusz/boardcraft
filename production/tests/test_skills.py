"""技能资产校验（skill_check.py）单元测试：schema 校验器、常量漂移、评估用例。"""

import json
import unittest
from pathlib import Path

import skill_check

SKILLS = skill_check.SKILLS_DIR


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


class TestMiniSchemaValidator(unittest.TestCase):
    def test_required_and_additional_properties(self):
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["a"],
            "properties": {"a": {"type": "string"}},
        }
        self.assertEqual(skill_check.validate({"a": "x"}, schema), [])
        self.assertTrue(skill_check.validate({}, schema))
        self.assertTrue(skill_check.validate({"a": "x", "b": 1}, schema))

    def test_enum_and_pattern(self):
        schema = {"type": "string", "enum": ["on", "off"]}
        self.assertEqual(skill_check.validate("on", schema), [])
        self.assertTrue(skill_check.validate("maybe", schema))

        pat = {"type": "string", "pattern": "^SLD-\\d{3}$"}
        self.assertEqual(skill_check.validate("SLD-001", pat), [])
        self.assertTrue(skill_check.validate("S1", pat))

    def test_type_union_and_integer(self):
        schema = {"type": ["string", "integer"]}
        self.assertEqual(skill_check.validate("v0.1", schema), [])
        self.assertEqual(skill_check.validate(1, schema), [])
        self.assertTrue(skill_check.validate(True, schema))

    def test_one_of_is_exclusive(self):
        schema = {
            "oneOf": [
                {"type": "object", "required": ["a"]},
                {"type": "object", "required": ["b"]},
            ]
        }
        self.assertEqual(skill_check.validate({"a": 1}, schema), [])
        # 两个分支同时满足 → oneOf 判失败
        self.assertTrue(skill_check.validate({"a": 1, "b": 2}, schema))

    def test_any_of_and_ref(self):
        schema = {
            "$defs": {"x": {"type": "object", "required": ["latex"]}},
            "oneOf": [{"$ref": "#/$defs/x"}, {"type": "object", "required": ["label"]}],
        }
        self.assertEqual(skill_check.validate({"latex": "a=b"}, schema), [])
        self.assertEqual(skill_check.validate({"label": "公式"}, schema), [])
        self.assertTrue(skill_check.validate({"other": 1}, schema))


class TestDrift(unittest.TestCase):
    """技能 schema 与代码常量漂移必须报错，不能静默通过。"""

    def setUp(self):
        self.board = _load(SKILLS / "compose" / "skill_board_generate" / "schema.json")

    def test_board_schema_matches_code(self):
        self.assertEqual(skill_check._drift_board_generate(self.board), [])

    def test_missing_layout_detected(self):
        self.board["$defs"]["slide"]["properties"]["layout"]["enum"].remove("list")
        issues = skill_check._drift_board_generate(self.board)
        self.assertTrue(any("板书布局" in i for i in issues), issues)

    def test_missing_element_type_detected(self):
        union = self.board["$defs"]["element"]["oneOf"]
        self.board["$defs"]["element"]["oneOf"] = [b for b in union
                                                   if not b["$ref"].endswith("/asset")]
        issues = skill_check._drift_board_generate(self.board)
        self.assertTrue(any("元素类型" in i for i in issues), issues)

    def test_illegal_callout_tone_detected(self):
        self.board["$defs"]["callout"]["properties"]["tone"]["enum"].append("danger")
        issues = skill_check._drift_board_generate(self.board)
        self.assertTrue(any("callout.tone" in i for i in issues), issues)

    def test_card_prefix_rule_is_skill_scoped(self):
        q = _load(SKILLS / "extract" / "skill_question_bank_build" / "schema.json")
        self.assertEqual(skill_check._drift_card(q, "skill_question_bank_build"), [])
        q["properties"]["card_id"]["pattern"] = "^CARD-(CON|TOP|QES|CMP|SYN)-\\d{4}$"
        issues = skill_check._drift_card(q, "skill_question_bank_build")
        self.assertTrue(any("卡片类型前缀" in i for i in issues), issues)

    def test_wiki_refine_must_not_auto_apply(self):
        s = _load(SKILLS / "curate" / "skill_wiki_refine" / "schema.json")
        self.assertEqual(skill_check._drift_wiki_refine(s), [])
        s["properties"]["auto_apply"] = {"const": True}
        issues = skill_check._drift_wiki_refine(s)
        self.assertTrue(any("auto_apply" in i for i in issues), issues)


class TestRepoSkills(unittest.TestCase):
    def test_all_skills_pass_with_eval(self):
        skill_schema = _load(skill_check.SKILL_SCHEMA)
        eval_schema = _load(skill_check.EVAL_SCHEMA)
        dirs = skill_check._skill_dirs()
        self.assertGreaterEqual(len(dirs), 5)
        for skill_dir in dirs:
            errors, _warns, _skips, row = skill_check.check_skill(
                skill_dir, skill_schema, eval_schema, run_eval=True)
            self.assertEqual(errors, [], f"{skill_dir.name} 校验未通过：{errors}")
            self.assertEqual(row["cases"]["failed"], 0, f"{skill_dir.name} 评估用例未通过")

    def test_auto_cases_all_executed(self):
        """每个技能至少 2 条自动化用例（正反各一），避免只剩人工用例空转。"""
        for skill_dir in skill_check._skill_dirs():
            cases = _load(skill_dir / "eval_cases.json")["cases"]
            auto = [c for c in cases if c["check"] != "manual"]
            kinds = {c["kind"] for c in auto}
            self.assertGreaterEqual(len(auto), 2, f"{skill_dir.name} 自动化用例不足")
            self.assertEqual(kinds, {"valid", "invalid"}, f"{skill_dir.name} 缺正/反样例")


class TestEvalRunner(unittest.TestCase):
    def test_good_board_case_passes(self):
        skill_dir = SKILLS / "compose" / "skill_board_generate"
        schema = _load(skill_dir / "schema.json")
        case = {"id": "T-1", "check": "board_lint", "target": "examples/good-01.json"}
        status, detail = skill_check.run_case(skill_dir, schema, case)
        self.assertEqual(status, "pass", detail)

    def test_bad_board_case_fails(self):
        skill_dir = SKILLS / "compose" / "skill_board_generate"
        schema = _load(skill_dir / "schema.json")
        case = {"id": "T-2", "check": "board_lint", "target": "examples/bad-01.json"}
        status, detail = skill_check.run_case(skill_dir, schema, case)
        self.assertEqual(status, "fail", detail)

    def test_card_without_source_id_fails(self):
        skill_dir = SKILLS / "extract" / "skill_textbook_extract"
        schema = _load(skill_dir / "schema.json")
        case = {"id": "T-3", "check": "card_frontmatter", "target": "examples/bad-card.md"}
        status, detail = skill_check.run_case(skill_dir, schema, case)
        self.assertEqual(status, "fail")
        self.assertIn("source_id", detail)

    def test_check_card_meta_rejects_bad_enum_and_id(self):
        schema = _load(SKILLS / "extract" / "skill_textbook_extract" / "schema.json")
        meta = {
            "card_id": "CARD-0101", "type": "note", "title": "x", "source_id": "SRC-X",
            "status": "pending", "created": "2026-12-13", "updated": "2026-12-13",
        }
        issues = skill_check._check_card_meta(meta, schema)
        joined = "；".join(issues)
        for token in ("card_id", "type", "status", "source_id"):
            self.assertIn(token, joined)

    def test_version_mismatch_detected(self):
        skill_dir = SKILLS / "compose" / "skill_board_generate"
        skill = _load(skill_dir / "skill.json")
        cases = _load(skill_dir / "eval_cases.json")
        self.assertEqual(skill["version"], cases["version"])


if __name__ == "__main__":
    unittest.main()
