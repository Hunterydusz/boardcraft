"""Bot 清单校验（bot_check.py）单元测试：权限、禁令覆盖、命令白名单、技能分类。"""

import json
import unittest
from pathlib import Path

import bot_check


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _schema():
    return _load(bot_check.BOT_SCHEMA)


def _repo_bot(name: str):
    return _load(bot_check.BOTS_DIR / name / "bot.json")


class TestRepoBots(unittest.TestCase):
    def test_all_bots_pass(self):
        skills = bot_check.skill_index()
        self.assertGreaterEqual(len(skills), 5)
        for bot_dir in bot_check.bot_dirs():
            errors, _warns, _row = bot_check.check_bot(bot_dir, _schema(), skills)
            self.assertEqual(errors, [], f"{bot_dir.name} 未通过：{errors}")

    def test_every_category_covered_or_reported(self):
        used = set()
        for bot_dir in bot_check.bot_dirs():
            used |= set(_repo_bot(bot_dir.name)["skill_categories"])
        self.assertTrue(used <= set(bot_check.CATEGORIES))
        self.assertGreaterEqual(len(used), 3)

    def test_no_duplicate_skillsets(self):
        keys = [tuple(sorted(_repo_bot(d.name)["skills"])) for d in bot_check.bot_dirs()]
        self.assertEqual(len(keys), len(set(keys)), "存在技能集完全相同的 Bot")


class TestPermissions(unittest.TestCase):
    def setUp(self):
        self.schema = _schema()
        self.skills = bot_check.skill_index()
        self.base = _repo_bot("bot-prep-teacher")

    def _check(self, mutate):
        data = json.loads(json.dumps(self.base))
        mutate(data)
        return bot_check.check_bot_data(self.base["bot_id"], data, self.schema, self.skills)

    def test_dropping_global_forbidden_is_error(self):
        """删掉「不直写 raw/」这条禁令必须报错——Bot 不能比全局更松。"""
        errors, _w, _row = self._check(
            lambda d: d["forbidden"].remove("不得直写 raw/ 原始归档：入库只能走 inbox/ + wiki_ingest"))
        self.assertTrue(any("raw/" in e for e in errors), errors)

    def test_fake_cli_is_error(self):
        errors, _w, _row = self._check(lambda d: d["cli_allow"].append("nuke-everything"))
        self.assertTrue(any("nuke-everything" in e for e in errors), errors)

    def test_skill_outside_category_whitelist_is_error(self):
        # prep-teacher 只允许 extract/compose，挂 curate 的技能应被拒
        errors, _w, _row = self._check(lambda d: d["skills"].append("skill_wiki_refine"))
        self.assertTrue(any("skill_wiki_refine" in e and "curate" in e for e in errors), errors)

    def test_unknown_skill_is_error(self):
        errors, _w, _row = self._check(lambda d: d["skills"].append("skill_not_exists"))
        self.assertTrue(any("skill_not_exists" in e for e in errors), errors)

    def test_inactive_skill_rejected(self):
        skills = {k: dict(v) for k, v in self.skills.items()}
        skills["skill_board_generate"]["status"] = "draft"
        errors, _w, _row = bot_check.check_bot_data(
            self.base["bot_id"], self.base, self.schema, skills)
        self.assertTrue(any("active" in e and "skill_board_generate" in e for e in errors), errors)

    def test_double_gates_required(self):
        errors, _w, _row = self._check(lambda d: d.__setitem__("gates", ["只有一条"]))
        self.assertTrue(any("gates" in e for e in errors), errors)

    def test_bot_id_must_match_dir(self):
        data = json.loads(json.dumps(self.base))
        data["bot_id"] = "bot-other-name"
        errors, _w, _row = bot_check.check_bot_data(
            self.base["bot_id"], data, self.schema, self.skills)
        self.assertTrue(any("bot_id" in e for e in errors), errors)

    def test_duplicate_skills_listed_twice_is_error(self):
        errors, _w, _row = self._check(lambda d: d["skills"].append(d["skills"][0]))
        self.assertTrue(any("重复" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
