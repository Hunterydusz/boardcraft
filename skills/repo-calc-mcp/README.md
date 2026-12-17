# repo-calc-mcp

确定性计算（T804 / KML-G2）。**数字只从这里出，模型不许自己算。**

公式住在**数据根下的 `formulas/registry.json`**（唯一事实源，只由本仓写），本包只做三件事：
按注册表求值、留痕可复算、把板书里的数重算一遍并比对。

> 注册表属内部数据资产，具体位置由 `BOARDCRAFT_DATA_ROOT` 决定（BC-DEC-KML-003），
> 不在本文件写死仓库内路径。

| 工具 | 作用 | 主要失败码 |
| --- | --- | --- |
| `calc_solve(formula_id, inputs, version?)` | 求值，返回 `steps` / `raw` / `value` | `E_FORMULA_NOT_FOUND` / `E_FORMULA_NOT_ACTIVE` / `E_INPUT_MISSING` / `E_DIV_ZERO` |
| `calc_verify(artifact, formula_id?)` | 重算板书里每个 `calc` 块并比对 | `E_CALC_MISMATCH` / `E_ROUNDING_LEAK` / `E_CALC_BLOCK_MISSING` |
| `calc_list_formulas(subject?, kp_id?)` | 列可用公式，供上游先探后算 | — |

## 白名单：只认这几种语法

表达式不是「先 eval 再想办法拦」，而是**解析成 AST 后逐节点过白名单，自己求值**，
执行路径上根本没有 `eval` / `exec` / `compile`。

| 允许 | 说明 |
| --- | --- |
| `+ - * /` | 四则运算 |
| 一元 `+ -` | 取负 |
| 数字常量 | 只认 int / float，不认字符串与布尔 |
| 变量名 | 必须是 `inputs` 声明过的入参 |
| `min(a, b, ...)` / `max(...)` | **唯一允许的函数** |

其余一律 `E_EXPR_REJECTED`：属性链（`a.b`）、下标（`a[0]`）、lambda、推导式、
条件表达式、`**` / `//` / `%` / 位运算、关键字参数、`*args` 解包、字符串常量。

**为什么放行 min/max。** 会计口径里「孰低」「孰短」「封顶」到处都是：可变现净值与成本孰低、
折旧年限取租赁期与剩余寿命孰短、权益法超额亏损以账面价值为限。没有 min/max，注册表就
只能把这些公式写成「请调用方自己先算好再传进来」，等于把计算又还给了模型。
这里只按**裸名字**放行，属性链、别名、关键字参数全部照拒。

## 舍入边界（工单硬要求）

**舍入只在 calc 内生效一次。**

- `calc_solve` 同时返回 `raw`（全精度）与 `value` / `value_str`（按注册表 `rounding` 舍入后的值）。
- `calc_verify` 会拦两种二次舍入：
  1. 板书层写了 `raw`，但它不等于全精度重算值 → `E_ROUNDING_LEAK`；
  2. 板书**宿主块**出现 `round` / `rounded` / `rounding` / `decimals` / `round_digits` → `E_ROUNDING_LEAK`。

为什么较真：如果 calc 算一次、板书层再 round 一次，同一份课件里就会出现两个口径的数，
而且是那种「两个都看着对、差 1 分钱」的错，事后极难定位。

## steps 可单独复算

每一步记 `{index, op, lhs, rhs, result}`。`lhs` / `rhs` 只有两种形态：原始数字字面量，
或 `$<index>` 指向前一步的结果。所以任何一步都能脱离整棵表达式树单独重放——
单测 `TestStepsReplayable` 就是把 `cases.json` 的 26 条全部这样重放一遍。

## 版本重放

`formula_id` 的当前定义是条目本身，历史口径放 `history[]`（每项含
`version / expr / inputs / rounding / citation`）。`calc_solve(..., version="1.0.0")`
会回落到历史快照并回填 `replayed: true`；找不到报 `E_VERSION_NOT_FOUND`。

历史版本的重放不受当前 `status` 阻断——历史快照本来就是冻结的。

## status 三态

| status | 含义 | 能否 `calc_solve` |
| --- | --- | --- |
| `stub` | 只登记了 id 与考点映射（T802 骨架期遗留） | 否，`E_FORMULA_NOT_ACTIVE` |
| `active` | expr 过白名单 + 入参声明一致 + citation 非空 | 是 |
| `retired` | 停用，只能按 `history` 重放 | 否 |

T804 已把会计科 26 条全部置 `active`。

## 命令

```powershell
pwsh skills/repo-calc-mcp/tasks.ps1 gate        # build + test + fixtures + KML-G2 正负例
python -m calc_mcp.cli audit                    # 全表结构自检（26 条能不能算）
python -m calc_mcp.cli list --kp-id kp-acc-03-02
python -m calc_mcp.cli solve --formula-id acc-dep-straight-line --inputs '{"cost":1000000,"residual_value":40000,"useful_life":5}'
python -m calc_mcp.cli verify --board path/to/board.json
```

`PYTHONPATH` 需指向 `src`（`tasks.ps1` 已设）。

## 数值基准

`tests/cases.json` 是 26 条公式的数值自检，`expect_value` 是舍入后的**精确字符串**。
这些数优先取 T803 题集里已实测过的值（例如 `acc-dep-straight-line` 取 192000、
`acc-interest-income` 取 57000），所以「注册表公式 ↔ 题集答案」是同一口径：
表里改一个数，两边必须同时改，否则 `test_all_cases` 立刻红。

## 与 repo-eval-mcp 的分工

`repo-eval-mcp` 的 `calc_accuracy` **只比对题集标准值，不自己算**（T803 的设计取舍，
避免两套口径）。真正把数字算出来的是本包。T805 把两者接起来后，评测链路才完整：
题集标准值 → 板书 calc 块 → `calc_verify` 重算 → 四分。
