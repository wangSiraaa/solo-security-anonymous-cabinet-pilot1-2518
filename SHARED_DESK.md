# 两社团共享上报柜 · 独立预约台（隐私情景实现与核验）

本文档对应题目后半段的新增系统。原有 `anon_station` 上报柜**一行未改**
（`git diff f2dbbd8 -- anon_station ...` 为空）；新增代码全部在
`shared_desk/` 包、`shared_scenario.py` 与 `tests/test_shared_desk.py`。

## 一句话回答

**公告可用格不会透露哪家还在等最后一段。** 公开看板只投影匿名格况（格号、
状态、段进度计数、到期时刻、容量），社团↔格位的对应关系只存在于独立预约台
的机密映射里，只有持值班凭证的内场经办方能 join 出来；各社团凭私密凭证只能
自查本社的诚实结果。

选定路线（题目允许二选一）：**按社团保住各自的一份**。

| 角色 | 合成社团名 | 身份 id | 办理方式 | 取得格位 |
| --- | --- | --- | --- | --- |
| 甲 | 青檐影像社 | `qingyan` | 预约窗口内**已签预约** `BK-…`，按场保证 1 份 | **W1**（两只既有格之一） |
| 乙 | 白塔胶片社 | `baita` | 无签约，普通件在截场前任一受理窗口收入 | **W2**（09:05:00 UTC，WIN-2） |
| 对照 | 墨痕诗社 | `momo` | 资格审核不通过 | 签约/受理均被 `CLUB_NOT_ELIGIBLE` 拒绝 |

公告 `PN-1` 生效后，晚件区额外启用一格 **L1**（公告前为 `closed`，不计容量；
公告后真实可使用容量 2 → 3）。

### 题面要求的精确落点（固定时间线，可复现）

会场日固定为 **2026-12-12（UTC）**，演示用 `SHARED_DESK_NOW` 注入确定性时钟：

| UTC 时刻 | 事件 | 断言 |
| --- | --- | --- |
| 07:00 | 注册三家合成社团、发值班凭证 | 凭证文件 `0600` |
| 08:00 | `PN-1` 开柜公告；W1/W2 可用，L1 启用 | 公告前 claimable=2，公告后=3 |
| 08:10 | 甲（青檐）签预约并保留 W1（3 段） | 西厅 active_hold=1、claimable=1 |
| 08:25 / 08:28:20 | 甲写第 0、1 段 | W1=`writing` 2/3，缺 `[2]`，半件占格 |
| 09:00 | `PN-2` 窗口提醒；WIN-2（09:00–09:30）与 LATE（09:00–10:00）开放 | 多条公示之一 |
| **09:05:00** | **乙经同一个 `report ask` 入口在 WIN-2 受理** | **乙真正取得 W2**（`seat_held=true`） |
| 09:06:40 / 09:10 / 09:11:40 | 乙写两段并签收 | W2 成件 `BT-clip-0;BT-clip-1`，持有释放 |
| 09:16:40 | `PN-3` 截场提醒（第三条公示） | 公示总数 3，均无身份 |
| **09:18:20** | **公共席连查电池（3 次重复 + 正/反序 + 分区 + 公示 + 接单说明）** | W1 半件期限 09:25，**尚余 400s，甲的占位仍有效**；主情景从不对主柜 reap |
| 09:20 | 换籍副本中，甲的新晚件单走 LATE 窗口 | 新单真实分到 **L1** 并交付 |
| 09:25 | 甲半件的明确期限（演示结束前不到期） | — |
| 10:00 | 截场 | 所有窗口均在此之前 |

**乙什么时候真能取得哪一格**：2026-12-12 **09:05:00 UTC**，在 `WIN-2`
（09:00–09:30，早于 10:00 截场）被受理的瞬间，收件柜在文件锁内原子认领西厅
第一个可接格——W1 已被甲的承诺/半件占用，于是乙取得 **W2**；该结果由私密
领位条代表，与命令名、通道名、出口名无关。

**公共席连查几次得不到半件归属**：在 09:18:20 的完整公共轨迹上，连查 3 次
JSON 逐字节相同；W1/W2/L1 按 `W1→W2→L1` 与反向两种次序查询结果相同；
全部公共产物扫描社团名/id/预约号/单 id/身份字段命中 **0**。

## 分层：经办方与可观察层分开

```text
shared_desk/
├── clock.py        # SHARED_DESK_NOW 确定性时钟
├── errors.py       # 稳定错误码与退出码
├── tokens.py        # HMAC 凭证/领位条/见证、0600 私文件、原子 JSON
├── store.py         # VenueStore：venue.json / cabinet.json / desk.json + 文件锁
├── cabinet.py       # 【经办方·新增收件柜】分区/格位状态机、容量依据、
│                    #   承诺留位、幂等写段、签收、TTL reap；完全不认识社团
├── desk.py          # 【独立预约台】资格、按场保证配额、公示窗口、签约、
│                    #   保留/释放份额、普通受理记录、order_id↔club 机密映射、
│                    #   换籍改派；社团自查与内场值班 join 视图
├── channels.py      # 同一种上报入口的本地通道往返签名见证
├── views.py         # 【可观察层】public_board / public_notices / 接单说明（纯投影）
│                    #   + 泄漏扫描
├── privacy.py       # 公共轨迹电池、换籍等价审计、旁观者推断规则
├── operations.py    # 事务用例编排（CLI/测试共用）
└── cli.py           # python -m shared_desk 命令行
shared_scenario.py   # 49 项断言的端到端情景（子进程）
tests/test_shared_desk.py  # 13 个测试（含整条情景与换籍审计）
```

状态目录（演示产物，gitignore）：

```text
shared-run/
├── venue/                # 收件柜 + 预约台的持久状态
│   ├── venue.json        # 场次、窗口绝对时刻、TTL、保证配额、分区拓扑
│   ├── cabinet.json      # 分区运行态、cells、orders（只有匿名 order_id）
│   ├── desk.json         # 社团/资格、公示、bookings、intakes、改派审计
│   ├── venue.key         # HMAC 密钥（0600）
│   └── deliveries/       # 成件 JSON/TXT
├── credentials/          # 两家社团凭证、值班凭证、私密预约/领位条、通道见证
├── branch-reap/          # 分支 R：未改动原柜的 reap 实验状态
├── branch-release/       # 份额保留/释放自检小世界
├── swap-world/venue/     # 分支 S：换籍实验的柜况副本
├── scenario-summary.json # 题面答案汇总
├── swap-report.json / swap-verdict.json
├── reap-branch.json / public-battery-summary.json / b-gets-w2.json
└── public-trace-battery.json
```

三条可见性边界（代码强制，不是口头约定）：

1. **公开看板/公示**（`views.public_board` / `public_notices`）只消费
   `cabinet.json` 事实与已发布公示，**不读 `desk.json` 的归属映射**；
   因此改预约台归属不可能改变任何公开字节。
2. **社团自查**（`selfcheck --club-credential`）先验签社团凭证与资格，再只
   返回该 `club_id` 名下 booking/intake 所 join 出的本社结果（格位、进度、
   缺段、期限、下一步、成件）。
3. **内场值班台**（`duty console --duty-token-file`）需要签发的 `sd_duty`
   值班凭证，才返回 `格位 → 社团名/id → 缺段/通道/事件` 的完整 join。

## 隐私核验：换籍等价实验（分支 S）

题目要求的突变核验实现为 `audit swap`，情景在 `shared-run/swap-world/venue`
副本上执行（主情景状态保持原样）：

1. 先采集固定时刻的完整公共轨迹 `trace_before`（全看板×3、逐格正/反序、
   分区看板、全部公示、接单说明）；
2. 记录 `cabinet.json` 的 SHA-256；
3. 凭值班凭证调用 `desk.reassign_booking`，把甲的签约预约 `BK-…` 的
   `club_id` 由 `qingyan` 改为 `baita`——**事务只标记 `desk.json` 脏**，
   收件柜文件不被写；
4. 再算 `cabinet.json` 哈希并采集 `trace_after`；
5. 比较规范化 JSON、跑泄漏扫描与四条旁观者推断规则。

最终判决（`evidence/05-swap-verdict.json`）：

```json
{
  "cabinet_bytes_unchanged": true,
  "public_traces_identical": true,
  "order_independent": true,
  "leaks": [],
  "inference": "indeterminate",
  "possible_half_owners": ["baita", "qingyan"],
  "affiliation_change": {"from_club": "qingyan", "to_club": "baita"}
}
```

换籍后私密层如实变化（乙自查多出 W1 半件、甲自查为空），而公开层不变；
随后在换籍世界里甲的**新单**经 LATE 窗口真实取得 L1 并交付——证明接单结果
由柜况/窗口决定，与预约席上的机密社团身份无关（“核新单结果”）。

旁观者尝试的四类侧信道均被覆盖：

- 从多个公示找“社团→格位”分配：公示只有容量/窗口/规则，无分配；
- 改变查询次序、重复连查：投影是状态与时间的纯函数，结果逐字节一致；
- 扫描全部公共 JSON 找社团名/id/预约号/身份键：0 命中；
- 对匿名半件做排除法：在两家合格社团的两个世界中公共观察完全相同，
  候选所有者仍为两家，信息熵不下降。

## 旧物证：先在 git worktree 独自跑占格用例（分支 R 的源头）

按要求，新增系统动工前，先把初始材料提交 `f2dbbd8` 在独立 worktree 中
**单独**跑了占格用例：

```bash
git worktree add -b old-evidence-run /tmp/old-evidence-worktree f2dbbd8
cd /tmp/old-evidence-worktree
env -u PYTHONPATH python3 -B baseline_checks/occupancy.py
# => The pending half keeps the cell until reap; a second ordinary reservation can then start.
```

记录：`evidence/01-old-occupancy-worktree.log`（含 worktree 提交/分支与
`anon_station` 包实际加载路径证明）；worktree 内旧 8 个测试全绿见
`evidence/02-old-worktree-tests.log`。该 worktree 保持干净，仍在
`git worktree list` 中。

情景内的**分支 R** 再在主工作树用**未改动的原柜** `anon_station` 复现同一
不变量并套上两社团叙事（`evidence/06-reap-branch.json`）：

- 单格、半件 2 段只写 1 段、`partial-ttl=60`；
- t=40s 乙式新单得到 `CABINET_FULL`；t=40 `reap count=0`；
- t=65s 执行**唯一一次正常实际回收** `reap count=1`（释放 1 号格）；
- t=65 新单 `ask` 成功，`seat_held=true, slot=1`——回收后正常接单。

新收件柜自身的等价 TTL/reap/再接单行为由
`tests/test_shared_desk.py::test_half_keeps_single_cell_until_reap_then_new_intake_wins`
覆盖（半件在截止前阻塞、`reap@69 count=0`、`reap@70 count=1`、新单接 W1）。

## 运行

```bash
# 端到端情景（49 项断言，子进程；重写 shared-run/ 与 evidence/03 日志需自行 tee）
./shared_demo.sh
# 或：python3 shared_scenario.py

# 全部测试（原 8 + 新 13 = 21）
python3 -m unittest discover -s tests -v

# 只跑新包测试
python3 -m unittest tests.test_shared_desk -v

# 旧物证基线
python3 baseline_checks/occupancy.py
python3 baseline_checks/transfer.py
```

手动体验公开层与内场层（时间用 `SHARED_DESK_NOW` 注入）：

```bash
python3 -m shared_desk init-venue --root /tmp/v \
  --booking-open 1797062400 --booking-close 1797064200 --cutoff 1797069600 \
  --window WIN-2:west:1797066000:1797067800 \
  --late-window LATE:late:1797066000:1797069600
SHARED_DESK_NOW=1797062400 python3 -m shared_desk club register --root /tmp/v \
  --club-id qingyan --name 青檐影像社 --credential-out /tmp/jia.json
SHARED_DESK_NOW=1797062400 python3 -m shared_desk notice publish --root /tmp/v \
  --notice-id PN-1 --title 公告 --text 正文
SHARED_DESK_NOW=1797067100 python3 -m shared_desk board --root /tmp/v          # 公共席
SHARED_DESK_NOW=1797067100 python3 -m shared_desk selfcheck --root /tmp/v \
  --club-credential /tmp/jia.json                                              # 社团自查
SHARED_DESK_NOW=1797067100 python3 -m shared_desk duty console --root /tmp/v \
  --duty-token-file /tmp/duty.json                                            # 内场
```

## 设计取舍备注

- 新柜**没有复用/修改** `anon_station` 的代码，只借鉴其文件锁、原子 JSON、
  HMAC 领位条与 TTL 状态机模式；两套系统可独立运行、互相印证同一安全不变量。
- 格位用稳定物理编号（W1/W2/L1）作为公开句柄；订单号 `ORD-…`、预约号
  `BK-…`、受理号 `INT-…` 均为随机不透明标识且绝不进入公开投影。
- 隐私保证的主张边界是**公共观察层的不可区分性**（含持公共看板的旁观者）。
  认证社团的自查天然能看到本社状态；“用本社私有知识 + 排除法推断另一社团”
  不属于公共层泄漏，且题目要求的换籍等价审计正是对公共层的形式化核查。
