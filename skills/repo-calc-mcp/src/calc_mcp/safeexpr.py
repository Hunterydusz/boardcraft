"""白名单算术表达式求值器（T804 的硬边界）。

设计约束（来自 T804 工单）：
- 禁 `eval` / `exec` / `compile` 之后的执行语义，只做「解析 → 走 AST 白名单 → 自己求值」；
- 禁属性访问、下标、lambda、推导式、条件表达式、关键字参数、星号解包、字符串/字节常量；
- 全流程 Decimal，不碰 float，避免 0.1+0.2 之类的失真；
- 每一步都留 Step，可单独复算（工单验收项）。

唯一的「函数调用」例外是 `min` / `max`：
会计口径里「孰低」「孰短」「封顶」到处都是（可变现净值、跌价准备、超额亏损以账面价值为限、
折旧年限取孰短），没有 min/max 就表达不全。这里只按**裸名字**放行这两个，
且实参必须是表达式，不接受 `**`、不接受关键字、不接受别名。
"""

from __future__ import annotations

import ast
import decimal
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

# 34 位有效数字足够表达任何会计场景，又能把 1/3 这类除不尽的循环小数压住
_CTX = decimal.Context(prec=34, rounding=decimal.ROUND_HALF_EVEN)

# 只有这两个函数名可以出现在 Call 里
_SAFE_CALLS = frozenset({"min", "max"})

_BIN_OPS = {
    ast.Add: ("add", _CTX.add),
    ast.Sub: ("sub", _CTX.subtract),
    ast.Mult: ("mul", _CTX.multiply),
    ast.Div: ("div", _CTX.divide),
}

_UNARY_OPS = {
    ast.USub: ("neg", lambda v: _CTX.minus(v)),
    ast.UAdd: ("pos", lambda v: v),
}


class ExprError(Exception):
    """表达式层的错误。`code` 供工具层直接透出给 Hermes。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Step:
    """一步运算。

    `lhs` / `rhs` 是「操作数的字面表达」：要么是原始数字，要么是 `$<index>` 指向前一步结果。
    这样每一步都能脱离整棵树单独复算（工单验收项：steps 每步可单独复算）。
    """

    index: int
    op: str
    lhs: str
    rhs: str
    result: str

    def to_dict(self) -> Dict[str, object]:
        return {
            "index": self.index,
            "op": self.op,
            "lhs": self.lhs,
            "rhs": self.rhs,
            "result": self.result,
        }


def dec(value: object) -> decimal.Decimal:
    """把入参收敛成 Decimal。

    走 str 中转，避免 float 的二进制尾巴（0.6 会变成 0.59999999999999997779…）。
    """
    if isinstance(value, decimal.Decimal):
        return value
    if isinstance(value, bool):
        # bool 是 int 的子类，但作为公式入参一定是写错了
        raise ExprError("E_INPUT_TYPE", f"入参不接受布尔值：{value!r}")
    if isinstance(value, int):
        return decimal.Decimal(value)
    if isinstance(value, float):
        return decimal.Decimal(str(value))
    if isinstance(value, str):
        try:
            return decimal.Decimal(value)
        except decimal.InvalidOperation as e:
            raise ExprError("E_INPUT_TYPE", f"入参不是合法数字：{value!r}") from e
    raise ExprError("E_INPUT_TYPE", f"入参类型不支持：{type(value).__name__}")


def parse(expr: str) -> ast.Expression:
    """语法解析。失败统一报 E_EXPR_PARSE（区分于白名单拒绝 E_EXPR_REJECTED）。"""
    if not isinstance(expr, str) or not expr.strip():
        raise ExprError("E_EXPR_PARSE", "expr 为空")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise ExprError("E_EXPR_PARSE", f"expr 语法错误：{e.msg}") from e
    _check_whitelist(tree)
    return tree


def _check_whitelist(tree: ast.AST) -> None:
    """逐节点过白名单。任何一处越界就整体拒绝，不做「尽力而为」。

    刻意不用 `ast.walk`：它会连 `op` / `ctx` 这类子节点一起吐出来（`ast.Add`、`ast.Load`），
    白名单就永远过不了。这里走自己的递归，只走「真正承载语义」的子节点。
    """
    if isinstance(tree, ast.Expression):
        _check_whitelist(tree.body)
        return

    if isinstance(tree, ast.BinOp):
        if type(tree.op) not in _BIN_OPS:
            raise ExprError(
                "E_EXPR_REJECTED",
                f"不支持的运算符：{type(tree.op).__name__}（仅 + - * /）",
            )
        _check_whitelist(tree.left)
        _check_whitelist(tree.right)
        return

    if isinstance(tree, ast.UnaryOp):
        if type(tree.op) not in _UNARY_OPS:
            raise ExprError(
                "E_EXPR_REJECTED", f"不支持的一元运算：{type(tree.op).__name__}"
            )
        _check_whitelist(tree.operand)
        return

    if isinstance(tree, ast.Name):
        if not isinstance(tree.ctx, ast.Load):
            raise ExprError("E_EXPR_REJECTED", "表达式里不允许赋值目标")
        return

    if isinstance(tree, ast.Constant):
        if isinstance(tree.value, bool) or not isinstance(tree.value, (int, float)):
            raise ExprError(
                "E_EXPR_REJECTED",
                f"只允许数字常量，收到 {type(tree.value).__name__}",
            )
        return

    if isinstance(tree, ast.Call):
        if not isinstance(tree.func, ast.Name) or tree.func.id not in _SAFE_CALLS:
            raise ExprError(
                "E_EXPR_REJECTED",
                "只允许 min() / max() 两个函数，且不能用属性链或别名",
            )
        if tree.keywords:
            raise ExprError("E_EXPR_REJECTED", "min/max 不接受关键字参数")
        for a in tree.args:
            if isinstance(a, ast.Starred):
                raise ExprError("E_EXPR_REJECTED", "min/max 不接受 *args 解包")
            _check_whitelist(a)
        return

    # 其余一律拒绝：Attribute（属性链）、Subscript（下标）、Lambda、ListComp、
    # IfExp、Starred、Dict、字符串常量等，全部堵死
    raise ExprError(
        "E_EXPR_REJECTED",
        f"表达式含不允许的语法节点：{type(tree).__name__}",
    )


def referenced_names(tree: ast.AST) -> List[str]:
    """取出表达式引用到的变量名（去重保序），供入参完整性校验。

    刻意跳过 `Call.func`：`min` / `max` 是函数名不是入参，混进来会让
    「inputs 是否覆盖表达式变量」这项校验永远误报。
    """
    seen: List[str] = []

    def walk(n: ast.AST) -> None:
        if isinstance(n, ast.Expression):
            walk(n.body)
        elif isinstance(n, ast.BinOp):
            walk(n.left)
            walk(n.right)
        elif isinstance(n, ast.UnaryOp):
            walk(n.operand)
        elif isinstance(n, ast.Name):
            if n.id not in seen:
                seen.append(n.id)
        elif isinstance(n, ast.Call):
            for a in n.args:
                walk(a)

    walk(tree)
    return seen


def _fmt(v: decimal.Decimal) -> str:
    """Decimal → 字符串，去掉无意义的尾随零，但保留整数形态。"""
    s = format(v, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


class _Evaluator:
    """递归求值，边算边记 Step。"""

    def __init__(self, values: Dict[str, decimal.Decimal]):
        self.values = values
        self.steps: List[Step] = []
        # 节点对象 → 该子树结果的引用表达（"$3" 或字面量）
        self.ref_of: Dict[int, str] = {}

    def _push(self, op: str, lhs: str, rhs: str, result: decimal.Decimal) -> str:
        idx = len(self.steps) + 1
        self.steps.append(Step(index=idx, op=op, lhs=lhs, rhs=rhs, result=_fmt(result)))
        return f"${idx}"

    def eval(self, node: ast.AST) -> Tuple[decimal.Decimal, str]:
        """返回 (值, 引用表达)。"""
        if isinstance(node, ast.Constant):
            v = dec(node.value)
            return v, _fmt(v)

        if isinstance(node, ast.Name):
            if node.id not in self.values:
                raise ExprError("E_INPUT_MISSING", f"缺少入参：{node.id}")
            v = self.values[node.id]
            return v, node.id

        if isinstance(node, ast.UnaryOp):
            v, ref = self.eval(node.operand)
            op_name, fn = _UNARY_OPS[type(node.op)]
            out = fn(v)
            return out, self._push(op_name, ref, "", out)

        if isinstance(node, ast.BinOp):
            lv, lref = self.eval(node.left)
            rv, rref = self.eval(node.right)
            op_name, fn = _BIN_OPS[type(node.op)]
            if op_name == "div" and rv == 0:
                raise ExprError("E_DIV_ZERO", f"除数为零：{lref} / {rref}")
            out = fn(lv, rv)
            return out, self._push(op_name, lref, rref, out)

        if isinstance(node, ast.Call):
            args = [self.eval(a) for a in node.args]
            if not args:
                raise ExprError("E_EXPR_REJECTED", f"{node.func.id} 至少要一个实参")
            vals = [a[0] for a in args]
            refs = [a[1] for a in args]
            out = min(vals) if node.func.id == "min" else max(vals)
            op_name = "min" if node.func.id == "min" else "max"
            # 多实参压成一条 step：lhs 收第一个，rhs 收剩下的逗号连接
            lhs = refs[0]
            rhs = ", ".join(refs[1:])
            return out, self._push(op_name, lhs, rhs, out)

        raise ExprError(
            "E_EXPR_REJECTED", f"求值阶段遇到未处理节点：{type(node).__name__}"
        )


def evaluate(
    expr: str, values: Dict[str, object]
) -> Tuple[decimal.Decimal, Sequence[Step]]:
    """求值入口：解析 → 校验入参 → 逐步算。返回 (未舍入结果, steps)。"""
    tree = parse(expr)
    names = referenced_names(tree)
    missing = [n for n in names if n not in values]
    if missing:
        raise ExprError("E_INPUT_MISSING", f"缺少入参：{', '.join(missing)}")

    conv: Dict[str, decimal.Decimal] = {n: dec(values[n]) for n in names}
    ev = _Evaluator(conv)
    value, _ = ev.eval(tree.body)
    return value, ev.steps


def check_against_inputs_spec(
    tree: ast.Expression, inputs_spec: Dict[str, object]
) -> List[str]:
    """校验表达式引用名 ↔ 注册表 inputs 声明是否一致。返回问题清单（空=一致）。"""
    problems: List[str] = []
    used = referenced_names(tree)
    declared = set(inputs_spec.keys())
    for n in used:
        if n not in declared:
            problems.append(f"表达式引用 {n}，但 inputs 未声明")
    for n in sorted(declared - set(used)):
        problems.append(f"inputs 声明 {n}，但表达式未使用")
    return problems
