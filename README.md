# 量化研究、回测与模拟交易平台

quant_lab 管理行情、Python 策略、实验和评审。配套的 quant_trade 提供 C++ 回测程序和常驻交易服务。两个仓库放在同一父目录下。[quant_lab 仓库](https://e.coding.net/xverse-git/rickon-self/quant_lab.git)

从 quant_lab 提交策略。研究回测与独立测验都由 C++ 推进交易日、模拟成交和记账。模拟盘复用冻结的 Python 策略，常驻 C++ 服务接收委托并按券商回报更新账户。第一次写策略先读[研究员指南](RESEARCH.md#从策略研究到模拟盘)，送审和冻结见[第三阶段使用说明](docs/第三阶段使用说明.md)。平台的设计背景见[系统设计](docs/从零重做量化系统设计.md)。

第一阶段采用明确约定、统一入口、自动记录和结果核验。默认用普通独立进程执行，macOS 系统沙箱改为可选。外层 AI 是否仍有文件、终端工具，不再作为本阶段完成的前提。外部自行计算的收益不能直接进入平台比较。

## 目录和职责

```text
quant_lab/
  main.py                 简短启动入口，不放业务逻辑
  core/
    data.py               行情检查、复权、单位和数据版本
    import_tushare.py      导入已保存的 Tushare 原始响应
    prepare_data.py        按标的、日期取数或导入响应，统一检查并保存版本
    cpp_backtest.py       调用 C++ 引擎，把成交和账户结果读回平台
    native.py             绑定和核验实验使用的 C++ 程序
    account.py / backtest.py  核验结果，保留历史 Python 模型供对照
    paper.py              用冻结策略和服务账户生成模拟盘意图
    strategy.py           公共策略加载和返回值检查
    report.py             公共收益、回撤、费用统计与比较
    records.py            保存材料、读取文件、自动核验
    research.py           研究和评审入口、任务范围、用量记录及执行安排
    periods.py / diagnostics.py 日期划分、搜索统计
    review_plan.py        平台固定的检测清单
    parameters.py         参数声明、合法扰动与敏感性报告
    review.py / walk_forward.py 送审、检查、冻结及滚动检验
    runner.py             执行一次分析或回测，处理超时和日志
    runner_entry.py        启动已保存的平台副本
    sandbox.py / worker.py 脚本进程和资源限制
    workspace.py          A 研究目标、E 实验和平台材料的目录约定
    gateway.py / cli.py    研究接入和命令行
    common.py / fixtures.py 公共函数和手工测试数据
  research/A-xxxx/         一个研究目标的整个周期，详见下节
  artifacts/platform/     按指纹保存的平台源码快照
  artifacts/engines/      按指纹保存的 C++ 回测程序
  examples/               固定的分析和策略源码样例
  config/                 人设置的任务配置
  data/                   原始响应和固定数据版本
  .runtime/               全局计算锁等临时状态，不提交 Git
  tests/ / scripts/       工程测试和固定示例；静态样本在 tests/fixtures/
  evidence/               当前改动的验证输出
```

`run_backtest` 是正式回测入口。`research.py` 选择实验绑定的平台，`runner.py` 通过 `cpp_backtest.py` 调用对应的 C++ 可执行文件。Python 策略只返回买卖或持有的理由和动作。查询历史运行时，平台读取留档明细并核对账本。

## 研究不限累计次数与时间

分析、回测、工程检查和送审内部计算均不设累计次数或目标总计算时间上限，继续记录实际运行和耗时。新任务不需 `budget`；旧任务的该字段仅为历史材料，不再限制执行。查询返回 `quota_policy.mode = "unlimited"`，`remaining` 各项为 `null`（无上限）。单次超时、内存和输出大小保护照常执行。

同一研究目标继续在原 A 的新 E 中推进，不为增加计算次数另建 A。研究节奏和停止条件按用户最新指令执行；旧运行、失败和尝试统计不清零。旧任务的工具权限、日期和事前采用条件需单独核对，取消累计限额不会隐式修改它们。

## 研究目标与实验目录

每个研究目标用一个 `A-xxxx` 编号，例如 `A-0001`；该目标下的每次实验用 `E-xxx` 子目录，例如 `E-001`。整个目标的代码、笔记、范围、历史用量和结果都归在同一个 A 目录：

```text
research/
  A-0001/
    README.md                     目标、整体进度、实验索引和最终结论
    notes.md                      可选的目标级笔记
    platform/
      task.json                   平台保存的固定范围、配置、历史用量和运行索引
      rejections/*.json           平台保存的拒绝记录
    E-001/
      analysis.py                 本次实验的分析代码
      strategy.py                 本次实验的策略代码
      notes.md                    实验依据、过程和结论
      platform/
        experiment.json           本 E 固定的平台源码版本，由平台维护
        run-编号/
          source.py               这次实际执行的源码副本
          input.json              参数、种子、A/E 归属、平台指纹和环境信息
          data.json               本次固定数据副本
          outcome.json            完成结果或失败原因，回测含订单、成交和账本
          supervisor.log          执行日志
          research_artifacts/     分析脚本生成的表格、图等
    E-002/
      ...
```

平台代码由各目标共享，按源码内容指纹保存：

```text
artifacts/platform/
  <源码指纹>/
    manifest.json                 文件清单与各文件指纹，不再内嵌源码
    core/*.py                     这一版平台源码，只保存一份
```

新 A/E 运行采用第 6 版记录格式，`input.json` 的 `platform.sha256` 指向上述公共快照；`experiment_binding_sha256` 关联 E 的版本绑定记录。平台源码不再内嵌到输入，也不创建每次运行自己的 `platform/core/`。同一源码版本跨 A、E、分析和回测仍只保存一份。Python、系统和依赖信息按每次运行的实际环境记录。

每个 E 第一次通过范围、源码和单次资源检查并提交计算时，把当时的平台源码版本固定到 `E-xxx/platform/experiment.json`；单纯写工作文件或查询不绑定。该 E 后续的分析、回测、失败修正和复算都执行同一个快照，重启或修改当前 core 不改变绑定。第一次计算即使失败，也保留绑定。新 E 才会绑定当时的新版平台，研究请求不能指定或替换平台版本。

例如，E-001 发现平台错误，可以在 E-001 的 notes.md 记录复现、修改及开发测试；修改真实 core 后，E-001 的正式研究运行仍用原版。由新 E-002 使用修复版做正式验证并继续原研究；A 的数据与范围不变，历史运行继续保留。版本绑定只管理执行版本，不会自动识别受影响实验或触发补跑，研究 AI 要根据问题和影响记录安排下一次实验。

公共快照写完临时目录后一次性发布；复用、执行前和查询时核验文件清单与指纹。实验绑定也参与运行输入指纹核验，缺失、被改动或与运行不符时拒绝，不用当前代码替代或自动修补。

旧运行继续按原格式查询。绑定历史 Python 回测的实验要迁到 C++，在同一 A 下新开 E，重新回测和送审。备份一个研究目标时，应一并保存它引用的数据版本、`artifacts/platform/<平台指纹>/` 和 `artifacts/engines/<引擎指纹>/cpp_backtest`。

A 是研究目标，E 是该目标下的实验，`run-编号` 是一次实际分析或回测。一次实验可以先分析再回测，也可以包含修正和复算，因此一个 E 下可能有多个运行。E 编号只在各自 A 内唯一；目标下各实验共用任务的范围，累计次数与耗时不设上限。改变想法或参数进行下一次实验时使用新 E 编号，不重置历史用量。

新目标编号为 `A-` 加 4 至 12 位数字，实验编号为 `E-` 加 3 至 12 位数字。目标由人使用开发入口建立，AI 可在已有目标内写新的实验工作文件，不需要另建任务。本次清理后，正式研究只保留 `A-9007`；旧工程目标和归档生成物已移除。旧记录兼容读取能力仍由临时目录中的回归测试覆盖。

例如，由人明确配置后创建目标并启动：

```bash
python3 -B main.py developer create-task A-0001 --config /path/to/goal-config.json
python3 -B main.py research A-0001
```

平台会创建目标目录，保存配置并生成 README；启动研究时同时返回目标目录、已有实验及其运行编号。AI 用现有文件入口写 `research/A-0001/E-001/analysis.py`、`strategy.py` 和 `notes.md`，所需普通子目录自动创建。目标级可写 README.md、notes.md；实验内可写 `.py/.md/.txt/.json/.csv/.svg` 工作文件，最多三层普通子目录。平台目录由平台维护，文件入口拒绝跨目标、路径逃逸及符号链接。

新目标的计算请求必须带 `experiment_id`；请求编号在整个 A 内唯一，建议使用 `E-001-analysis-v1` 这种名字。提交实际源码时，平台默认关联该实验的 `analysis.py` 或 `strategy.py`；文件不存在就保存这份提交源码，已有文件内容不一致则明确拒绝，要求先更新工作文件。可用 `source_path` 指明本实验下的其他 Python 文件。运行只执行保存的副本，后续编辑工作文件不改变旧运行。

```json
{
  "operation": "run_analysis",
  "arguments": {
    "experiment_id": "E-001",
    "request_id": "E-001-analysis-v1",
    "source": "def analyze(data, params, output_dir): return {\"rows\": len(data)}",
    "params": {},
    "question": "检查本次实验的数据输入"
  }
}
```

也可以从实际工作文件直接提交；实验编号可由路径推断，显式提供时必须一致：

```bash
python3 -B main.py run_backtest A-0001 --experiment E-001 --source research/A-0001/E-001/strategy.py --request-id E-001-backtest-v1
python3 -B main.py read_run A-0001
```

恢复研究时，先查 A 的状态，再读目标 README 和对应实验的 notes.md；用运行编号查询或比较结果。原始数据版本仍由公共数据能力保存，每次运行也有数据副本，便于按目标追溯材料。每份源码目前独立提交，辅助函数放在该源码中；工作目录里其他 Python 文件不会自动作为依赖装入研究进程。

目录工程示例已经固定为手工数据，不进行策略搜索：

```bash
python3 -B scripts/goal_workspace_demo.py --goal A-0001 --output /tmp/quant-goal-demo
```

它在一个 A 下建立两个 E，完成分析、两条固定策略、一次同输入复算，并把交互和结果索引存到该 A 的 platform 内；已有目标不会重置，重复请求只查旧记录。

E 固定版本的工程演示使用手工数据和明确的故障注入，也必须指定独立工作区：

```bash
python3 -B scripts/experiment_version_demo.py --goal A-0001 --output /tmp/quant-version-demo
```

它在 E-001 固定故障版并记录失败；恢复正常平台后，同一 E 再次研究运行仍用故障版，E-002 才采用正常版继续。不会修改当前 core 或重置已有目标，重复运行只查询已有请求。

## 运行方法

研究平台使用 Python 3.11 及以上版本，回测使用 C++20 和 CMake。神经网络训练额外使用 PyTorch，安装和验收见[训练使用说明](docs/神经网络训练使用说明.md)。从 quant_lab 根目录执行以下命令构建相邻仓库里的引擎。更新 C++ 后可重新构建，新实验会绑定新版本。

```bash
cd /Users/rickon/src/learn/quant_lab
cmake -S ../quant_trade/backtest -B ../quant_trade/build/backtest -DCMAKE_BUILD_TYPE=Release
cmake --build ../quant_trade/build/backtest --target cpp_backtest
cmake -S ../quant_trade -B ../quant_trade/build/debug -DCMAKE_BUILD_TYPE=Debug
cmake --build ../quant_trade/build/debug --target cpp_trader
python3 -B main.py --help
python3 -B scripts/hand_account.py
python3 -B -m unittest discover -s tests -v
```

当前正式研究是建设银行 `A-9007`。下列命令只查询已有记录，不新增计算或占用次数：

```bash
python3 -B main.py read_run A-9007
python3 -B main.py inspect_data A-9007 --request '{"fields":["date","raw_close","close"]}'
```

已有 A 可以按用户授权通过 `python3 -B main.py developer enable-stage3 A-9007 --reason '用户授权开放滚动检验和送审'` 开放第三阶段。平台保存权限扩展，保留原配置、历史哈希和运行；查询返回实际生效权限。未预先设置采用条件的旧目标先提供完整检测报告，冻结授权保持关闭。详见 [旧目标入口开放](docs/第三阶段使用说明.md#为已有-a-开放入口)。

新研究的任务配置可从 `config/research.example.json` 复制，再由人明确目的、数据、范围、费用和单次资源保护后创建下一个 A 编号目标。示例引用已有建设银行数据，不会修改 A-9007 的范围或历史配置。

`data/` 保留建设银行 `601939.SH` 的固定数据和原始响应。旧招商银行样本已移到 `tests/fixtures/tushare-600036/`，用于导入、复权和分红回归，不是正式研究目标。工程生成的运行副本与临时输出请放到仓库外的独立目录。

## 按标的和日期准备数据

准备数据是人使用的开发入口。先明确标的、起止日期（包括指标需要的前置历史），准备完成后，再用返回的 `data_version` 创建范围固定的新任务。它不会修改已有任务的固定数据范围。

本项目独立读取 `config/tushare.local.json` 中的 `token`。它已被 Git 忽略，示例模板是 `config/tushare.example.json`；新克隆时复制模板并填入自己的令牌。已有本地配置优先，不再搜索老仓库或父目录的 `.env`；没有本地配置时才读取显式设置的 `TUSHARE_TOKEN` 环境变量。空白或损坏的本地配置直接报错，不悄悄回退。令牌不放在命令参数、源码、日志或运行材料里。

账号权限说明（用户于 2026-10-19 确认）：账号积分很高，绝大部分接口可调用，且已付费开通 **A 股个股分钟级、A 股 ETF 分钟级、美股日线** 数据。AI 应主动评估并使用这些能力，具体研究要求见 [Tushare 使用指引](RESEARCH.md#主动用好-tushare-数据能力)。当前导入和回测的支持范围需单独核对；新增频率或市场先完成相应适配。

配置好后可通过 HTTPS 实际联网取数。本机 Python 默认没有根证书时，程序会加载 macOS 自带的 `/etc/ssl/cert.pem`；仍校验证书和域名，不修改系统设置，也不忽略显式指定的证书配置：

```bash
python3 -B main.py developer prepare-data --symbol 000001.SZ --start 2024-01-01 --end 2024-01-31 --fetch
```

如果使用聊天中已连接的 Tushare 数据工具，先输出同一套六个请求，按原样调用工具，再保存响应并导入：

```bash
python3 -B main.py developer prepare-data --symbol 601939.SH --start 2023-12-01 --end 2024-12-31 --plan
python3 -B main.py developer prepare-data --symbol 601939.SH --start 2023-12-01 --end 2024-12-31 --receipts data/receipts/6d1e638c0fd2c8a529ba465215db02be65424ac754c3ef8a911f74a990211d95
```

`--plan` 只生成请求；`--receipts` 只导入，不联网。响应目录包含 `daily.json`、`adj_factor.json`、`trade_cal.json`、`dividend.json`、`stk_limit.json`、`suspend_d.json`。每个文件保存 `provider`、`retrieved_at_utc`、`request` 和原始 `rows`；实际格式见上述已联网取得的示例。原始响应另存到 `data/receipts/内容指纹/`，检查通过后才保存数据版本。

一次最多 1831 个自然日，不自动拆分或扩展范围。日历、行情、因子和涨跌停必须完整且没有重复；达到接口条数上限就拒绝，不能把截断当完整。分红接口的 `end_date` 指财报年度，因此该接口按标的取全部记录，再检查本范围。现金分红使用税前每股金额 `cash_div_tax`，账户按任务税率计算；分红登记、除息、支付跨越数据边界时要求人重新指定范围。通用入口暂不支持送转股和停牌，因子变化却没有可解释的事件也会阻断。上述自动核对不等于逐份公告人工审计。

本次已实测“已连接工具联网取数 → 原始响应 → 通用入口检查和保存”，平安银行 2024 年 1 月共 22 个交易日。迁为独立仓库后，又用本地配置实际调用 HTTPS 日线接口，取得 2024-01-02 的一条平安银行行情；配置和直接取数均已实测。

字段与协议依据：[Tushare HTTP 调用](https://tushare.pro/document/1?doc_id=130)、[日线及单位](https://tushare.pro/document/2?doc_id=27)、[分红字段](https://tushare.pro/document/2?doc_id=103)。

## 执行方式和运行中查询

任务配置可选 `"execution_mode":"process"`（默认，普通独立进程），或 `"execution_mode":"seatbelt"`（macOS 系统沙箱）。选择沙箱后若环境不具备条件，本次明确失败，不自动改为普通进程。两种方式都保留超时、普通子进程清理、内存采样、输出限制和错误记录；每次运行的 `input.json` 保存实际选用方式。

计算仍然串行，但另一终端可以用 `read_run`、`inspect_data` 查询，也能比较此前已完成的运行。相同请求编号、相同内容返回原尝试，不重新计算或扣次数；进行中的记录返回 `running`，尚未提交的结果不会显示为成功。新计算遇忙会明确提示稍后提交。只有确认写锁空闲才处理上次中断，避免把正在计算的任务误判为失败。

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
root = "/Users/rickon/src/learn/quant_lab"
result = inspect_data(root, "stage1-rebuild-real", fields=["date", "raw_close", "close"])
state = read_run(root, "stage1-rebuild-real")
```

新 A 目标还需提交 `experiment_id`（实验编号）；计算请求提交 `request_id`（请求编号）、`source`（实际源码）、`params`（参数）、`question`（研究问题）及可选 `seed`（随机种子）、`retry_of`（关联原运行）。资金、费用、标的、数据版本和单次资源保护由已有任务确定。新研究命令行用 `--source research/A-xxxx/E-xxx/文件.py --request-id 编号`，其余参数通过 `--request` 或 `--request-file` 传入。

`read_run` 的筛选形状为 `{"run_id":"运行编号","date":"2024-07-11"}`；`compare_runs` 为 `{"run_ids":["运行编号一","运行编号二"]}`。比较条件包含资金、期间、成交费用、数据和平台运行环境；不一致时返回具体差异，不给相对基准差额。交易次数指实际成交笔数，期末持仓按市值计入资产。

研究接入命令 `python3 -B main.py research 任务编号` 会主动返回 [RESEARCH.md](RESEARCH.md)、任务设置、历史尝试和累计用量，之后每行接收一个 JSON（结构化文本）请求。它也提供约定工作区内的文件读写。无需另建聊天界面或 AI 调度系统。

## 策略和分析接口

```python
def decide(history, holding, params):
    return {"target": 1, "reason": "工程对照：持续持有"}
```

普通策略的 `decide` 接收三个位置参数。定义了 `prepare_month` 的策略使用第四个参数接收当月模型。两种形式都使用普通同步函数。`history` 按时间升序，只含前置历史及截至当前收盘的数据：后复权 `open/high/low/close`、原始 `raw_open/raw_high/raw_low/raw_close`、因子 `factor`、原始成交量 `volume` 和成交额 `amount`。价格使用十进制文本；成交量和成交额的单位看数据元信息，不做复权。

`holding` 是当时的账户快照，含持股数 `quantity`、是否持仓 `has_position`、可用现金 `available_cash` 和可卖股数 `available_quantity`。新策略可返回 `{"action":"buy","reason":"满足加仓条件"}`，也可选择 `sell` 或 `hold`。兼容写法 `target=1` 表示希望持有，已有仓位时会保持。一次返回选用一种形式，并附上理由。

真实回测先用平台小数据执行完整链路。每次独立运行只初始化一次随机种子、加载一次策略，然后逐日调用同一个函数；随机序列正常向前走。小数据检查和正式回测分别使用新的独立进程，状态不混用。策略应按入参作决定，不把进程内全局变量当作跨重启需要保存的交易状态，也不要依赖电脑当前时间。同种子复算能检查已测代码的复现性，不能证明任意脚本都没有隐藏依赖。

分析使用 `analyze(data, params, output_dir)`，返回可保存为 JSON 的值，可以生成 `.csv/.json/.txt/.svg` 文件。它可以分析整段获准开发历史；分析产物明确标记为研究脚本产物，不能冒充平台账户收益，也不作为策略的未来数据输入。SVG 图按不可信文本保存，不自动执行。

## 账户、时序与记录

- 当日收盘决定买卖。默认半小时模型在次日按正式开盘价确定限价，买单按执行时的可用资金、投资比例、费用和整手数量报单。回测逐分钟估算成交，到期处理剩余数量。
- 成交和资产估值使用原始价格；后复权分析价为当日原始价乘当日因子。缺数据、未来才可用的字段、未支持事件会阻断。
- 股权登记日保存资格，除息日形成应收分红，到账日才转现金。到账前不能使用这笔应收；本模型保守地在到账日开盘执行之后入账。公司事件日取消昨日未执行订单，等待收盘重新决定。
- 已支持核定范围内的现金分红及整数拆股。停牌、配股等未支持情形明确拒绝；不自行删年份绕开问题。日线涨跌停和成交量无法证明真实可成交，采用保守成交假设。
- C++ 用整数记录金额，单位为万分之一元，分项费用取到分。回测截止时不虚构卖出，保留现金、持仓和应收款。
- 运行先保存或核验公共平台快照，保存研究源码、配置和数据，再持久记录运行尝试，之后执行指纹对应的平台快照。单写入者文件锁避免重复启动；错误、超时和中断保留，相同请求不会再次计算。
- 完成后自动核对文件内容、版本、决策日期、订单关联、账本及统计。保存成功状态失败，就不返回成功。中断记录即使留下计算结果，也不能进入比较。
- 查询及比较再次检查原始材料，包括保存的平台代码。指纹有助于发现差异，但不能阻止同权限者一起修改文件和指纹。AI 解释写入对应 A/E 的 README 或 notes.md。

普通进程能够读取宿主上有权限的其他文件，也能够联网，因此不能声称完整安全隔离或杜绝主动绕过。平台正常调用只传入截至当日的历史，这是一项输入约定，不是普通进程的文件访问限制。明确选择系统沙箱时，才限制脚本读取工作区外文件、写平台文件、联网及派生进程；它仍不限制外层 AI 工具。

内存按研究进程组的实际占用采样，超限后终止，不是硬分配上限。正常子进程随运行结束或超时一起清理；普通模式不防御脚本故意脱离进程组。输出限制约束通信和平台收集的产物，不能限制普通模式任意写宿主文件。这些边界适用于有人参与的本地协作。

本阶段结果只证明已测工程链路。历史数据事后下载，无法证明每个历史时点可取得同样数据；真实样例的费率、滑点和统一 20% 分红税是固定测试情景，不代表个人账户实际税费。A-9007 已开展限定次数的开发研究；尚未采用候选、连接账户或部署交易。

验证结果和本轮复核见 [ACCEPTANCE.md](ACCEPTANCE.md)。均线接口样例保留[分析代码](examples/analyses/ma5_forward.py)和[策略代码](examples/strategies/ma5.py)。旧工程运行、归档副本及无引用的平台快照已清理；A-9007 的研究文件、原始响应、数据版本和所引用的平台快照完整保留。

策略准备送审时应在回测前提交 `parameter_spec`，说明参数的类型、合法范围及约束；平台自动生成敏感性检查点并报告实际交易变化。空参数不再默认免检。旧运行保留，补充说明后在新 E 复算。完整格式见 [参数说明与敏感性检查](docs/参数说明与敏感性检查.md)。
