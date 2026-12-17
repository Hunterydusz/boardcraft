"""规则目录（唯一来源）。

编号体系沿用 L0xx–L3xx：
- L0xx 结构层：文件能否被读懂（必填字段、版本、帧序列）
- L1xx 引用层：板书引用的东西是否存在（资源、考点、科目）
- L2xx 数值层：数字是否可溯源（calc 块、自洽性、单一板书文件）
- L3xx 版式层：能读但不该这样（空文本、标题过长、单帧过载）

只 `error` 阻断门禁；`warning` 入报告但不阻断。
新增规则只追加编号，不复用已发布编号（BC-TDM-001 纪律）。
"""

RULES_VERSION = "1.0.0"

# 教材科目短码（BC-KML-001 已定案）
SUBJECTS = ("acc", "aud", "fm", "eco", "tax", "str")

# kp_id 形如 kp-acc-01-01
import re

KP_ID_RE = re.compile(r"^kp-(acc|aud|fm|eco|tax|str)-(\d{2})-(\d{2})$")

SUPPORTED_BOARD_SCHEMA = ("1.0.0",)

RULES = [
    # ---------- L0xx 结构层 ----------
    dict(code="L001", band="L0", severity="error", since="0.1.0",
         applies_to="board",
         message="缺少必填顶层字段",
         hint="board.json 至少需要 schema_version / board_id / subject / kp_ids / frames"),
    dict(code="L002", band="L0", severity="error", since="0.1.0",
         applies_to="board",
         message="board schema_version 不在支持列表",
         hint="当前只支持 1.0.0；升级契约须新建决策，不做隐式兼容"),
    dict(code="L010", band="L0", severity="error", since="0.1.0",
         applies_to="board",
         message="frames 为空",
         hint="板书至少要有一帧；空板书不应进入渲染"),
    dict(code="L011", band="L0", severity="error", since="0.1.0",
         applies_to="board",
         message="frame.order 重复或不连续",
         hint="order 必须是从 1 开始的连续整数，渲染按此排序"),
    dict(code="L012", band="L0", severity="error", since="0.1.0",
         applies_to="board",
         message="frame 缺少 frame_id 或 title",
         hint="帧标识用于 step_index 与留证回溯，不得留空"),
    # ---------- L1xx 引用层 ----------
    dict(code="L101", band="L1", severity="error", since="0.1.0",
         applies_to="board",
         message="assets 引用的文件不存在",
         hint="路径按 board.json 所在目录解析；资源缺失须回 L1 重新导出"),
    dict(code="L102", band="L1", severity="error", since="0.1.0",
         applies_to="board",
         message="kp_ids 为空或含非法考点编号",
         hint="考点是正确性的锚点；无考点的板书不得进入评测"),
    dict(code="L103", band="L1", severity="error", since="0.1.0",
         applies_to="board",
         message="subject 不是六科短码之一",
         hint="acc / aud / fm / eco / tax / str"),
    # ---------- L2xx 数值层 ----------
    dict(code="L201", band="L2", severity="error", since="0.1.0",
         applies_to="board",
         message="数字没有 calc 块（裸数字）",
         hint="数字必须来自 calc_solve，带 formula_id 与 trace_id（BC-KML-001 §6.3）"),
    dict(code="L202", band="L2", severity="error", since="0.1.0",
         applies_to="board",
         message="calc 块缺少 formula_id 或 trace_id",
         hint="缺任一即无法溯源，视同裸数字"),
    dict(code="L203", band="L2", severity="error", since="0.1.0",
         applies_to="board",
         message="calc 结论与元素 value 不自洽",
         hint="steps 末步 result 必须等于 value；舍入只发生在 calc 内"),
    dict(code="L210", band="L2", severity="error", since="0.1.0",
         applies_to="tree",
         message="同一产物目录出现第二个板书文件（bom*.json）",
         hint="板书只有 board.json 一份（BC-DEC-KML-002）；出现 bom 文件即失败"),
    # ---------- L3xx 版式层 ----------
    dict(code="L301", band="L3", severity="warning", since="0.1.0",
         applies_to="board",
         message="元素文本为空",
         hint="空文本会渲染成空白区块，删掉或补文案"),
    dict(code="L302", band="L3", severity="warning", since="0.1.0",
         applies_to="board",
         message="帧标题过长",
         hint="标题建议 ≤ 60 字，超出会挤压正文区域"),
    dict(code="L310", band="L3", severity="warning", since="0.1.0",
         applies_to="board",
         message="单帧元素过多",
         hint="单帧建议 ≤ 12 个元素，超出影响可读性"),
]

RULES_BY_CODE = {r["code"]: r for r in RULES}


def rules_catalog():
    """返回规则目录（浅拷贝，避免调用方改到常量）。"""
    return [dict(r) for r in RULES]
