# repo-gen-mcp

板书三件套生成：`gen_outline` → `gen_script` → `gen_board`。属于 KML 支线的生成段
（T806），上接考点本体与公式注册表，下接 `repo-calc-mcp` 回填 `calc` 块。

## 它守的三条线

| 纪律 | 表现 | 为什么 |
| --- | --- | --- |
| 缺适配器不中断 | `degraded:true` + `adapter_error:E_ADAPTER_MISSING`，`ok:true` | 六科适配器会分批训完；缺一科不能让另外五科出不了稿 |
| 数字只能来自公式 | 正文出现裸数字 → `E_BARE_NUMBER`（年份、日期、考点编号除外） | 板书上的数字必须能被 `repo-calc-mcp` 复算，写死的数字等于不可验算 |
| 板书只有一份 | 目录里出现 `bom*.json`/`board-*.json`/第二份板书 → `E_MULTI_BOARD` | 两套板书格式必然漂移（BC-DEC-KML-002） |

## 端点与适配器

端点、模型、密钥都走环境变量，**不入库**；清单 `config/adapters/manifest.json` 只存
适配器 id 与状态，因为它是 PUBLIC 文件。

```powershell
$env:BOARDCRAFT_LLM_BASE  = 'http://127.0.0.1:8000/v1'
$env:BOARDCRAFT_LLM_MODEL = 'your-base-model'
$env:BOARDCRAFT_LLM_KEY   = ''            # 本地端点通常留空
$env:BOARDCRAFT_LLM_TIMEOUT = '60'
```

未配 `BASE`/`MODEL` 时 `Provider.mode` 为 `offline`，脚本走确定性模板并在 `provider.notes`
里写清原因——降级是显式状态，不冒充模型产出。密钥只报 `key_set:true/false`，任何分支都不回显。

## 命令

```powershell
$env:PYTHONPATH = 'src'

python -m gen_mcp.cli audit                    # 清单自检：六科齐全 + 基座 env 已声明
python -m gen_mcp.cli outline --subject acc --kp kp-acc-03-02
python -m gen_mcp.cli script  --subject acc --kp kp-acc-03-02 `
  --calcs '[{"formula_id":"acc-dep-straight-line","inputs":{"cost":1000000,"useful_life":5}}]'
python -m gen_mcp.cli board   --subject acc --kp kp-acc-03-02 --script-file s.md --out out
python -m gen_mcp.cli check   --dir out        # 只许一份板书
python -m gen_mcp.cli chain   --subject acc --kp kp-acc-03-02 --out out   # 离线全链演练
```

`gen_script` 的 `calcs` 与 `no_formula` **必须二选一**。都不给返回 `E_NO_CALC_PLACEHOLDER`：
那说明还没决定这个考点算不算数，返回错误比生成一段没数字的稿子有用。

## 占位语法

```
{{calc:acc-dep-straight-line|cost=1000000,residual_value=40000,useful_life=5}}
```

`gen_board` 把它落成 `slides[].calcs[] = {formula_id, inputs, value:null, needs_calc:true}`，
`meta.needs_calc` 汇总。值由 `repo-calc-mcp` 回填，本包不自己算——生成器与计算器分开，
才能保证"算错了是计算器的错，不是模型的错"。

## 门禁

```powershell
pwsh -NoProfile -File tasks.ps1 gate
```

跑：compileall → 20 条契约测试 → 重建两份临时清单 → 1 正例（离线全链 degraded）+ 4 负例
（裸数字 / 未声明无公式 / 第二份板书 / 清单缺科目仍能出稿）。全部离线可跑，不依赖网络与密钥。

## 目录

```
src/gen_mcp/
  paths.py        仓库根与清单定位（BOARDCRAFT_ADAPTER_MANIFEST 可覆盖）
  manifest.py     适配器清单加载 / 解析 / 自检
  llm.py          OpenAI 兼容端点客户端（urllib 标准库，无第三方依赖）
  script_lint.py  脚本契约：占位提取 + 裸数字拦截
  board.py        board.json 构建、唯一性检查、写盘
  tools.py        三个工具的业务编排（唯一读"业务"的地方）
  server.py       MCP stdio 服务（JSON-RPC）
  cli.py          门禁与人工试跑入口
```

## 许可

Apache-2.0，见 `LICENSE`。
