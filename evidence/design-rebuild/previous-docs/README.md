# 量化研究平台：第一阶段

五个入口已经可以实际使用：查数据、跑分析、跑回测、比较、读明细。手工账和真实日线样例已运行，最终 **33 项测试通过**。结果和失败记录均保留在本目录。

**权限隔离尚未全部完成。** 生成脚本的系统沙箱和研究接入的权限检查已经实测；当前 Codex 聊天仍有宿主文件/终端工具，本项目不能收回这些权限，因此只能有人监督使用，不能验收为可放手运行的研究员。没有接模拟盘，也没有开展第二阶段策略搜索。

## 先亲手看两件事

在 macOS 普通终端运行，Python 3.11 及以上；本机实测为 Python 3.13。无需安装依赖，也不用旧项目虚拟环境。

```sh
cd /Users/rickon/src/learn/mew_czsc_trader/quant_lab
python3 -B scripts/hand_account.py
python3 -B main.py read_run stage1-final-real
```

第一条应得到买入后现金 `4995.00`、按 10.50 元估值总资产 `10245.00`、卖出后现金 `10489.50`。第二条显示真实样例的配置、历史尝试和额度；3 次回测（买入持有、5 日均线、同输入复算）和 1 次分析已使用完毕。

再看分红当天的账户，亲自核对登记、到账和现金：

```sh
python3 -B main.py read_run stage1-final-real --request '{"run_id":"run-4927bb2c7e174544bbe1e9c52c43404b","date":"2024-07-11"}'
```

## 五个入口

每个入口都绑定一个已存在任务，不能传 `role` 提权、改变数据/费用/额度或创建任务。直接命令和普通 Python 函数共用同一检查。Python 用法见 `research.py` 的同名函数，例如 `read_run(root, task, run_id=...)`。

| 入口 | 主要输入 | 输出 |
| --- | --- | --- |
| `inspect_data` | 可选标的、起止日期、字段 | 来源、版本、覆盖、原始/后复权数据、事件 |
| `run_analysis` | 实际源码、一个参数对象、请求编号 | 分析结果、日志、研究产物和运行编号 |
| `run_backtest` | 实际源码、一个参数对象、请求编号 | 平台计算的指标、决定、订单、成交、流水、每日资产 |
| `compare_runs` | 同任务的运行编号列表 | 可比性、差异原因、同口径指标、相对首行的利润差 |
| `read_run` | 无编号读任务；有编号可按日期或成交筛选 | 剩余额度、配置、机器结果、错误和明细 |

```sh
python3 -B main.py inspect_data stage1-final-real --request '{"start":"2024-07-09","end":"2024-07-12","fields":["date","raw_close","close","factor","volume"]}'
python3 -B main.py compare_runs stage1-final-real --request '{"run_ids":["run-4927bb2c7e174544bbe1e9c52c43404b","run-3c1c7f6d68ba4b6fbe1fe103c8bac91e"]}'
```

下面是**重复查询已执行请求**的可运行示例；请求编号、源码和内容相同，不再执行、不再扣额度。换源码却沿用编号会报冲突。

```sh
python3 -B main.py run_backtest stage1-final-real --source strategies/buy_hold.py --request-id buy_hold --request '{"params":{},"question":"固定样例的工程验证，不检验策略有效性"}'
python3 -B main.py run_analysis stage1-final-real --source analyses/overview.py --request-id overview --request '{"params":{},"question":"导出价格表和图，核对研究产物路径"}'
```

## 研究和开发怎样启动

**研究接入：** 人启动 `python3 -B main.py research stage1-final-real`。程序先返回 [研究员说明](RESEARCH.md)、工具列表、任务与剩余额度，之后每行接收一个 JSON（结构化文本）。可直接粘贴：

```json
{"operation":"read_run","arguments":{}}
{"operation":"inspect_data","arguments":{"start":"2024-07-10","end":"2024-07-11","fields":["date","raw_close","close"]}}
{"operation":"write_file","arguments":{"path":"notes/observation.md","content":"这里写解释，不改机器结果。"}}
```

研究接入只提供五个入口和受限文件读写：只允许 `strategies/`、`analyses/`、`notes/` 内一层普通文件；路径穿越、符号链接、平台/任务/结果路径、终端执行、新建任务和交易操作均拒绝。计算请求传 `source` 源码文本、`request_id`、可选 `params/question/seed/retry_of`。`seed` 是随机种子，`retry_of` 关联以前的运行。

它是可用的逐行工具接入协议，**不是已自动安装到当前聊天的插件，也不是外层 agent 的操作系统账户隔离**。若接入其他 AI 客户端，必须由人只开放这组工具、禁用其他宿主工具；这一点尚未在当前 Codex 会话实现或验证。不改聊天应用的全局设置。

**人用开发入口：** `python3 -B main.py developer --help`。可以导入固定数据、按人工配置创建任务。`config/stage1-final-real.json` 是一份完整配置。下面命令只应由人明确开始新任务时运行；研究工具不提供它：

```sh
python3 -B main.py developer create-task my-approved-task --config config/stage1-final-real.json
```

开发代码就在本目录。开发结束后，应关闭开发工具权限，再接入研究工具。单独写一个“研究员”角色字段不会收回宿主权限。脚本 `scripts/setup_examples.py` 是人用工程准备工具，存在的任务不会覆盖或清零。

## 数据、成交和账户口径

- 固定真实样例是 `600036.SH`，2024 年全年；2023 年 12 月只作前置历史。来自连接的 Tushare 数据工具：263 日原始行情/因子/涨跌停，397 日完整自然日日历，回测实际 242 个交易日。原始返回和请求保存在 `data/source/`，没有凭据。达到接口条数上限、日历/行情/因子不齐、重复、非法价格、未知事件均阻断。
- 后复权算法版本是 `raw_times_daily_factor_v1`：当日原始价乘当日因子，符合 [Tushare 说明](https://tushare.pro/document/2?doc_id=146)。原始成交量仍为手（1 手 100 股），成交额仍为千元。真实成交和估值只用 `raw_*`。历史行情是事后下载，**没有逐日历史版本证明当时可得性**，报告注明这一局限。
- 买入单位 100 股、价格步长 0.01 元，参考 [上交所主板交易机制](https://english.sse.com.cn/start/trading/mechanism/)。单次持有或空仓、不借钱；收盘后决定，次日开盘按不利滑点成交，所以当天买入不会当天卖出。数量按已知收盘价、费用和资金比例预先固定，跳空后现金不足整单拒绝，不暗中缩量。
- 开盘涨停不买、开盘跌停不卖；滑点价越过涨跌停或日内范围也拒绝。没有盘口/排队/成交量参与率模型，不能证明现实一定能成交。第一版研究接口不提交限价单；底层限价保护已测试，超出限价保守不成交。
- 真实样例初始资金 10 万，使用 95% 可用现金；佣金 0.03%、最低 5 元、双边过户费 0.001%、卖出税费 0.05%、不利滑点 0.1%。**这些是固定测试情景，不是用户账户确认费率。** 费用各项按分四舍五入，买价向上/卖价向下按价格步长舍入，资金使用十进制 `Decimal` 计算。
- 2024-07-10 登记，07-11 除息并支付，每股税前 1.972 元。来源见原始 `dividend.json`、[招行分红页面](https://www.cmbchina.com/CMBIR/intro.aspx?curchnl=struc&type=StockInfo) 和 [实施公告检索入口](https://s3gw.cmbimg.com/lb50.01-cmbweb-prd/CIOAMananger/20240703/bbb6b765-eda2-453e-9966-68061a7ff02b.pdf)。公告 PDF 本次网页打开失败，其日期/金额取得检索摘要支持；详细记录以已保存 Tushare 响应为准。示例固定按 20% 计分红税，在除息日先计应收、支付日开盘成交之后转现金，**不实现真实个人账户按持有期补税**。这是一种保守测试情景。
- 手工数据支持整数倍拆股且除权日可交易；真实送转股、配股、碎股、停牌估值等未核定情况明确阻断。公司事件日取消昨天未执行的订单，当天收盘重新决定。
- 已持有仍看多就继续持有，不每天再平衡；分红不自动加仓。期末持仓按市值保留，不虚构卖出。买入持有也走同一引擎、费用和时间顺序。

## 执行记录和限制

先保存编号、代码、数据和平台源码快照，再原子落盘占用额度，再执行快照。平台使用文件锁一次执行一项计算；子进程继承写锁，调用方消失也不能立即重复启动。状态写入使用临时文件替换并同步磁盘。失败和拒绝均留记录；状态不清时标记中断、按预留时间收费，不自动重跑。

已接受且启动的失败消耗次数；小数据使用单独检查额度。每个真实账户计算单独计数；同编号相同请求只读原记录，新编号重算再次计数。分析另有次数/时间限制，无法自动数清一段分析代码内部偷偷筛过多少规则。文件损坏会阻断；完整工程备份、断电后的文件系统保证不在本阶段验收内。

运行最终状态以 `record.status` 为准。调用方中断时，监督器可能已经写出了 `outcome.json`，它仍作为诊断材料保留，但不能据此把“中断”改称“完成”；比较入口不会接受这种运行。

生成代码从加载前就受 macOS 系统沙箱约束；只读本次代码和必要运行库，只有本次分析产物目录可写，禁止网络、系统服务访问、派生进程和向平台发送信号。策略通过管道逐日接收历史，不共享完整历史或账户内存。超时监督器终止所有研究进程；测试已验证调用方被杀后仍到期停止。内存按实际驻留内存每轮/等待周期检查，**属于采样阈值，有短暂超出窗口，不是内核硬内存配额**。日志/返回/文件总量和文件数也有限制。

系统沙箱无法启用就失败，绝不降级成普通 Python 执行。当前 Codex 工具本身的沙箱不支持直接嵌套 `sandbox-exec`；本次测试通过对指定命令的一次性授权在正常宿主环境执行。普通 macOS 终端可直接运行，不需更改应用全局权限。Linux、Windows、容器方案未实现。

记录保存 `random.seed`、Python/系统版本和完整平台代码。固定样例已复现；使用时钟、系统随机数、集合遍历等的任意脚本不保证一致。隔离启动 `-I` 会忽略环境中的哈希种子设置，因此不承诺字符串哈希顺序一致。只给过去输入，也无法证明策略没有把早已看过的答案写进代码。

## 验收和文件

```sh
python3 -B -m unittest discover -s tests -v
python3 -B scripts/demo.py stage1-final-real
```

第二条重用同编号查已有结果，当前不会增加回测次数；真正重新计算要由人创建新的明确预算任务。最终报告见 [阶段验收记录](ACCEPTANCE.md)，完整测试输出见 [evidence/test-final.log](evidence/test-final.log)。第一轮失败日志也保留。

`runs/<编号>/` 内有 `input.json`、`source.py`、`data.json`、`platform/`、`outcome.json`、日志；分析另有 `research_artifacts/`。账户结果由平台写，说明另放 `notes/`。内容指纹能发现改动，不能阻止拥有宿主开发权限的人同时改文件和指纹。没有数据库、后台定时服务或交易账户。
