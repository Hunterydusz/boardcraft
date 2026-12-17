"""题解卡片答案完整性回归校验。

派生器（question_bank_import.py）应在入库前剔除无答案题；已派生题卡不得回流
空答案或「见解析 / 待解析 / 待补」占位。覆盖两种形态：
- 单题卡：`## 答案` 段落非空；
- 题集聚合卡：表格每行最后一列（答案列）非空、非占位。

本测试只校验卡片结构，不依赖 raw 题库大 JSON；答案与题库的一致性由导入链路
直取 `answer` 字段保证，人工复核后才允许晋升 stable。
"""

import re
import unittest

import common

# 占位 / 无依据答案；客观题正确项应已在选项 correct 中恢复，不应留空
PLACEHOLDERS = {"", "见解析", "待解析", "待补", "（解析待补）", "解析待补", "无"}
ANS_RE = re.compile(r"## 答案\s*\n\s*([^\n]*)")


class TestQuestionCards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cards = common.load_json(common.CARD_MANIFEST).get("cards", [])
        cls.questions = [c for c in cards if c.get("type") == "question"]

    def _body(self, card: dict) -> str | None:
        path = common.ROOT / card["path"]
        if not path.exists():
            return None
        return common.split_frontmatter(path.read_text(encoding="utf-8"))[1]

    @staticmethod
    def _is_placeholder(ans: str) -> bool:
        ans = ans.strip()
        if ans in PLACEHOLDERS:
            return True
        return any(w in ans for w in ("待补", "待解析", "见解析"))

    def test_single_card_answer_present(self):
        bad: list[str] = []
        for card in self.questions:
            body = self._body(card)
            if body is None or "## 答案" not in body:
                continue
            m = ANS_RE.search(body)
            ans = m.group(1).strip() if m else ""
            if self._is_placeholder(ans):
                bad.append(card["card_id"])
        self.assertEqual(bad, [], f"单题卡存在空/占位答案：{bad}")

    def test_chapter_card_answer_column_present(self):
        bad: list[tuple[str, str]] = []
        for card in self.questions:
            body = self._body(card)
            if body is None or "## 答案" in body:
                continue  # 单题卡由上一用例覆盖
            for line in body.splitlines():
                if not line.startswith("|") or "---" in line or "序号" in line:
                    continue
                cols = [x.strip() for x in line.strip("|").split("|")]
                if len(cols) < 4:
                    continue
                ans = cols[-1]
                if self._is_placeholder(ans):
                    bad.append((card["card_id"], cols[0]))
        self.assertEqual(bad, [], f"题集卡存在空/占位答案行：{bad}")

    def test_question_cards_have_source(self):
        # 每张题卡必须回指来源（source_id 在 frontmatter 或 manifest source_ids）
        missing = []
        for card in self.questions:
            sid = card.get("source_id") or (card.get("source_ids") or [""])[0]
            if not sid:
                missing.append(card["card_id"])
        self.assertEqual(missing, [], f"题卡缺少来源回指：{missing}")


if __name__ == "__main__":
    unittest.main()
