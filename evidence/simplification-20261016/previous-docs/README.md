# 量化研究平台：第一阶段

按 [更新后的设计文档](../docs/从零重做量化系统设计.md) 实现，核心代码统一放在 `core/`。当前提供数据、账户、唯一的历史回测和五个研究入口。它们供后续 AI 研究使用；固定版本、本地模拟盘和券商模拟接口留到后续阶段。

第一阶段采用明确约定、统一入口、自动记录和结果核验。外层 AI 是否仍有文件、终端工具，不再作为本阶段完成的前提。现有脚本沙箱继续保留，它只约束脚本进程。外部自行计算的收益不能直接进入平台比较。

## 目录和职责

```text
quant_lab/
  main.py                 简短启动入口，不放业务逻辑
  core/
    data.py               行情检查、复权、单位和数据版本
    import_tushare.py      导入已保存的 Tushare 原始响应
    account.py            数量、费用、已确认成交、分红及账户核对
    backtest.py           唯一的逐日回测；判断历史订单能否成交
    strategy.py           公共策略加载和返回值检查
    report.py             公共收益、回撤、费用统计与比较
    records.py            保存材料、读取文件、自动核验
    research.py           五个入口、任务范围、预算及执行安排
    runner.py             执行一次分析或回测，处理超时和日志
    runner_entry.py        启动已保存的平台副本
    sandbox.py / worker.py 脚本进程和资源限制
    gateway.py / cli.py    研究接入和命令行
    common.py / fixtures.py 公共函数和手工测试数据
  strategies/             候选策略源码
  analyses/               分析源码
  notes/                  人或 AI 的解释，与机器结果分开
  config/                 人设置的任务配置
  data/                   原始响应和固定数据版本
  tasks/                  已用额度、运行索引和拒绝记录
  runs/                   每次运行的源码、数据、平台副本及结果
  tests/ / scripts/       工程测试和固定示例
  evidence/               验证输出；旧记录继续保留
```

`research.py` 安排计算，`runner.py` 管理一次执行；它们都调用 `backtest.run`，没有第二套逐日回测。账户接收已确定的成交再记账，不判断历史成交。查询时的账本核对和统计复算不调用策略，也不重新撮合，因此不扣回测次数。

## 运行方法

使用 Python 3.11 以上版本和标准库，无第三方依赖。当前脚本执行适配 macOS 的 `sandbox-exec`；不支持的环境明确报错。运行命令前进入本目录：

```bash
cd /Users/rickon/src/learn/mew_czsc_trader/quant_lab
python3 -B main.py --help
python3 -B scripts/hand_account.py
python3 -B -m unittest discover -s tests -v
```

已完成的本次工程示例使用 `stage1-rebuild-hand`、`stage1-rebuild-real` 两个任务。查询不启动计算：

```bash
python3 -B main.py read_run stage1-rebuild-real
python3 -B main.py inspect_data stage1-rebuild-real --request '{"start":"2024-07-10","end":"2024-07-12","fields":["date","raw_close","close","factor"]}'
```

需要重新执行固定工程示例时，由人指定一个新的任务前缀：

```bash
python3 -B scripts/setup_examples.py --prefix stage1-example
python3 -B scripts/demo.py stage1-example-hand
python3 -B scripts/demo.py stage1-example-real
```

准备脚本不会重置已有任务。示例固定运行买入持有、5 日均线和买入持有复算，再运行一次价格分析，不做参数搜索。相同请求再次提交只查原记录；确实重新计算需要新请求编号并重新计数。

真实样例沿用已保存的数据：招商银行 `600036.SH`，2024 年执行区间，2023 年 12 月作为前置历史。数据、交易日历、因子、分红、涨跌停及停牌查询的原始响应在 `data/source/`。导入过程验证覆盖和响应限制，不发起新的取数请求。

## 五个入口

| 入口 | 作用 |
| --- | --- |
| `inspect_data`，查看数据 | 按任务范围返回价格、单位、来源、事件和版本 |
| `run_analysis`，运行分析 | 执行分析脚本，保存返回值、日志和表格等产物 |
| `run_backtest`，运行回测 | 由平台计算订单、成交、账户、收益和回撤 |
| `compare_runs`，比较结果 | 自动检查同任务已有材料，比较口径；不会偷偷重跑 |
| `read_run`，查看记录 | 返回任务余额，或按运行编号、日期、交易编号查明细 |

普通函数位于 `core.research`，例如：

```python
from core.research import inspect_data, read_run
root = "/Users/rickon/src/learn/mew_czsc_trader/quant_lab"
result = inspect_data(root, "stage1-rebuild-real", fields=["date", "raw_close", "close"])
state = read_run(root, "stage1-rebuild-real")
```

计算请求提交 `request_id`（请求编号）、`source`（实际源码）、`params`（参数）、`question`（研究问题）及可选 `seed`（随机种子）、`retry_of`（关联原运行）。资金、费用、标的、数据版本和额度由已有任务确定。命令行用 `--source strategies/文件.py --request-id 编号`，其余参数通过 `--request` 或 `--request-file` 传入。

`read_run` 的筛选形状为 `{"run_id":"运行编号","date":"2024-07-11"}`；`compare_runs` 为 `{"run_ids":["运行编号一","运行编号二"]}`。比较条件包含资金、期间、成交费用、数据和平台运行环境；不一致时返回具体差异，不给相对基准差额。交易次数指实际成交笔数，期末持仓按市值计入资产。

研究接入命令 `python3 -B main.py research 任务编号` 会主动返回 [RESEARCH.md](RESEARCH.md)、任务设置、历史尝试和剩余额度，之后每行接收一个 JSON（结构化文本）请求。它也提供约定工作区内的文件读写。无需另建聊天界面或 AI 调度系统。

## 策略和分析接口

```python
def decide(history, holding, params):
    return {"target": 1, "reason": "工程对照：持续持有"}
```

`decide` 必须是接收三个位置参数的普通同步函数。`history` 按时间升序，只含前置历史及截至当前收盘的数据：后复权 `open/high/low/close`、原始 `raw_open/raw_high/raw_low/raw_close`、因子 `factor`、原始成交量 `volume` 和成交额 `amount`。价格使用十进制文本；成交量和成交额的单位看数据元信息，不做复权。

`holding` 是实际持仓，如 `{"quantity":100,"has_position":true}`，不是上次希望达到的目标，也不是可修改的账户。策略只返回两个字段：`target` 必须是整数 0 或 1，不能是布尔值；`reason` 必须有实际文字，且不超过 1000 字。缺函数、参数数量错误、额外返回字段、空理由或运行错误均明确失败并留记录。

真实回测先用平台小数据执行完整链路。每次策略调用重新加载模块命名空间，并重置已保存的标准库随机种子；不要依赖跨日全局变量、无序集合的遍历顺序或电脑当前时间。导入模块仍可能保留内部状态，这些措施不能证明任意脚本都没有隐藏依赖。需要跨日状态时，再增加明确的保存和恢复接口。

分析使用 `analyze(data, params, output_dir)`，返回可保存为 JSON 的值，可以生成 `.csv/.json/.txt/.svg` 文件。它可以分析整段获准开发历史；分析产物明确标记为研究脚本产物，不能冒充平台账户收益，也不作为策略的未来数据输入。SVG 图按不可信文本保存，不自动执行。

## 账户、时序与记录

- 当日收盘决定，下一交易日开盘尝试成交。数量按决定时已知价格、现金和费用确定；跳空后钱不够，整单拒绝，不按未来价格缩量。
- 成交和资产估值使用原始价格；后复权分析价为当日原始价乘当日因子。缺数据、未来才可用的字段、未支持事件会阻断。
- 股权登记日保存资格，除息日形成应收分红，到账日才转现金。到账前不能使用这笔应收；本模型保守地在到账日开盘执行之后入账。公司事件日取消昨日未执行订单，等待收盘重新决定。
- 已支持核定范围内的现金分红及整数拆股。停牌、配股等未支持情形明确拒绝；不自行删年份绕开问题。日线涨跌停和成交量无法证明真实可成交，采用保守成交假设。
- 金额用十进制计算、分项费用取到分。回测截止时不虚构卖出，保留现金、持仓和应收款。
- 运行先保存源码、配置、数据和平台副本，再持久记录额度，之后执行已保存的副本。单写入者文件锁避免重复启动；错误、超时和中断保留，相同请求不会再次扣次数。
- 完成后自动核对文件内容、版本、决策日期、订单关联、账本及统计。保存成功状态失败，就不返回成功。中断记录即使留下计算结果，也不能进入比较。
- 查询及比较再次检查原始材料，包括保存的平台代码。指纹有助于发现差异，但不能阻止同权限者一起修改文件和指纹。AI 解释另存 `notes/`。

脚本进程禁止网络、派生子进程、读取项目完整历史和修改平台文件；内存按进程实际占用采样，超限后终止，不能称为硬内存配额。时间限制和调用方异常退出后的进程清理由工程测试验证。这些保护不等同于限制外层 AI 的文件和终端权限。

本阶段结果只证明已测工程链路。历史数据事后下载，无法证明每个历史时点可取得同样数据；真实样例的费率、滑点和统一 20% 分红税是固定测试情景，不代表个人账户实际税费。没有开始自主研究、采用候选、连接账户或部署交易。

验证结果和运行编号见 [ACCEPTANCE.md](ACCEPTANCE.md)。旧运行仍在 `runs/`，旧文档在 `evidence/design-rebuild/previous-docs/`；旧平台副本保持原结构，读取时核验原版本，不转换成新版运行。
