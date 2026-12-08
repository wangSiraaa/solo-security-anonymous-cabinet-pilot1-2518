# 匿名影像上报站接入层（本地文件 / 进程重开演示）

影像在这里只是数段短字符串。系统由两部分组成：

- **网关 CLI**：核对本地模拟无线通道给出的 HMAC 往返见证，受理首问、换线迁移、幂等写段和最终签收。
- **上传柜状态文件**：固定数量的暂存格，用带文件锁的原子 JSON 写入保存；每条 CLI 命令都是一个全新进程，关掉终端或重启网关后状态仍在。

仅使用 Python 3 标准库。

## 一句话回答：席位在谁手里？

在默认的 **有期限预约模式（`reservation`）** 下，首问成功后席位属于上传柜中的那一单，由终端**私下保存的领位条（ticket）**代表；它不属于无线线路、通道回报或出口名称。

- 换了无线线路：持原领位条 + 新通道的有效当前见证执行 `migrate`，即可把同一单迁到新通道，原格不变。
- 只把往返回报上的通道名改成另一条通道、却没有有效签名或没有办理迁移：正文会被拒绝。
- 两台终端即使使用同一个 `--egress` 出口名，也仍然靠各自不同的领位条区分；出口名从不参与授权。
- 已受理的预约在 TTL 内必须占格；超时且执行 `reap` 后才可释放。
- 写了一半的件仍是 `writing` 状态并占格；换线、进程重开、重复回报都不会把它变成“已释放”。
- 重复首段按“同一领位条/同一幂等键 + 同一内容”做幂等确认；同序号但内容不同会报 `SEGMENT_CONFLICT`。不同终端即使首段内容相同，也不会互相合并。
- 最终签收后状态为 `delivered`，成件写入 `deliveries/`；持有关系释放、格子可被新单循环使用，但检查时仍能看到“已交付成件”，也可用 `clear-slot` 显式清格。

系统也实现了对照的 **无逐人状态模式（`onwrite`）**：首问只返回签名凭单，`seat_held=false`；直到“有效当前见证 + 首段正文”在文件锁内原子抢到格子，才产生席位。早拿到凭单的人也可能在首段写入时收到 `FULL_AT_FIRST_SEGMENT`。因此 `retry_allowed=true` 只表示“允许再来试”，绝不表示保住了席位。

## 运行完整情景演示

```bash
python3 demo.py
# 或
./demo.sh
```

演示全部通过子进程执行 `python -m anon_station ...`，覆盖：

1. 两个终端共用同一出口；A 首问后、写入前离开，再从新线回来；未迁移前拒绝，迁移后写同一格；重复/冲突首段、B 与 A 的完整交付。
2. 只有一个暂存格的班次：空格新单 → 当前见证 → 篡改回报通道被拒 → 有效异通道见证但未迁移被拒 → 还原回报后写入 → 迁移后续段 → 正常交付。
3. 新单首问前已有一件欠最后一段：它保持 `writing` 并阻塞新预约；不能清格，也不能算作已释放；只有超过明确的半件期限后 `reap` 才释放。
4. `onwrite` 对照：空问不占格，两个凭单持有者竞争唯一格，后到首段收到客满错误。
5. 8 个进程并发争抢 1 个格时，恰好 1 个成功、7 个得到 `CABINET_FULL`。

演示后的本地状态保留在：

```text
demo-run/
├── two-terminals/
├── single-slot/
├── partial-blocks/
└── onwrite/
```

可反复查看，例如：

```bash
python3 -m anon_station inspect --state demo-run/two-terminals
python3 -m anon_station inspect --state demo-run/partial-blocks --json
```

## 手动走一遍

### 1. 初始化两格预约柜

```bash
STATE=/tmp/anon-manual
rm -rf "$STATE"
python3 -m anon_station init \
  --state "$STATE" \
  --slots 2 \
  --policy reservation \
  --reservation-ttl 3600 \
  --partial-ttl 7200
```

### 2. 本地模拟通道往返并首问

```bash
python3 -m anon_station roundtrip \
  --state "$STATE" --channel line-A --out "$STATE/witness-a.json"

python3 -m anon_station ask \
  --state "$STATE" \
  --witness "$STATE/witness-a.json" \
  --segments 3 \
  --egress shared-exit.example \
  --ticket-out "$STATE/ticket-a.json"
```

领位条文件权限为 `0600`。网关状态中只保存它的 SHA-256 指纹。

### 3. 关机/换线后，新通道见证不能直接写

```bash
python3 -m anon_station roundtrip \
  --state "$STATE" --channel line-A-new --out "$STATE/witness-a-new.json"

# 未迁移：退出码 7，CHANNEL_MIGRATION_REQUIRED
python3 -m anon_station write \
  --state "$STATE" \
  --ticket-file "$STATE/ticket-a.json" \
  --witness "$STATE/witness-a-new.json" \
  --index 0 --data 'seg-0;'
```

### 4. 持私下领位条办理迁移，然后续办

```bash
python3 -m anon_station migrate \
  --state "$STATE" \
  --ticket-file "$STATE/ticket-a.json" \
  --witness "$STATE/witness-a-new.json"

python3 -m anon_station write \
  --state "$STATE" \
  --ticket-file "$STATE/ticket-a.json" \
  --witness "$STATE/witness-a-new.json" \
  --index 0 --data 'seg-0;'
```

重复同一命令会返回 `"duplicate": true`，段数仍为 1；把 `--data` 改掉则返回 `SEGMENT_CONFLICT`。

继续写入并签收：

```bash
python3 -m anon_station write --state "$STATE" \
  --ticket-file "$STATE/ticket-a.json" --witness "$STATE/witness-a-new.json" \
  --index 1 --data 'seg-1;'

python3 -m anon_station write --state "$STATE" \
  --ticket-file "$STATE/ticket-a.json" --witness "$STATE/witness-a-new.json" \
  --index 2 --data 'seg-2'

python3 -m anon_station deliver --state "$STATE" \
  --ticket-file "$STATE/ticket-a.json" --signoff '值班签收人'

python3 -m anon_station inspect --state "$STATE"
```

## 暂存格状态

`inspect` / `status` 会明确区分：

| 状态 | 含义 | 是否占席位 |
| --- | --- | --- |
| `empty` | 空格 | 否 |
| `reserved` | 已受理的有期限占位，尚无正文 | 是 |
| `writing` | 已写入若干段，仍缺段，可能是半件 | 是 |
| `complete` | 片段齐全，等待最终签收 | 是 |
| `delivered` | 已最终签收并交出成件 | 持有关系已释放，记录仍可见，格子可循环或显式清理 |
| `expired` / `abandoned` | 预约或半件超过明确期限，`reap` 后释放 | 清理后否 |

关键错误码：

- `CABINET_FULL`（退出码 3）：预约模式首问时已满，或无状态模式首段原子分格时已满。
- `REPORT_CHANNEL_MISMATCH`（退出码 4）：回报外层通道名与签名见证不一致。
- `INVALID_TOKEN`（退出码 4）：领位条/凭单/见证伪造或过期。
- `CONFLICT` / `SEGMENT_CONFLICT` / `SLOT_NOT_RELEASABLE`（退出码 5）。
- `CHANNEL_MIGRATION_REQUIRED`（退出码 7）：见证来自另一通道且本单未迁移。

## 无逐人状态模式

```bash
STATE=/tmp/anon-onwrite
rm -rf "$STATE"
python3 -m anon_station init --state "$STATE" --slots 1 --policy onwrite

python3 -m anon_station roundtrip --state "$STATE" --channel cafe --out w.json
python3 -m anon_station ask --state "$STATE" --witness w.json \
  --segments 2 --voucher-out v.json
# 响应中 seat_held=false

python3 -m anon_station write --state "$STATE" \
  --voucher-file v.json --witness w.json \
  --index 0 --data first --ticket-out t.json
```

如果另一个请求已在文件锁内先占了唯一格，这里会返回 `FULL_AT_FIRST_SEGMENT`；此前的凭单不是席位。

## 制作台（production_desk）：回执“全件已签”不等于同出一处

上传柜的 `delivered` 只证明**每一单各自**完成了最终签收；两张独立单即使文字完全相同，也不会因此变成同一部练习。制作台只从 `deliveries/` 里**已签收**的成件导入，并为实际签交的每段建立可核记录：

- **可核作品（work）**：一次签收成件 = 一个 work（`WORK-<rid>`），带来源 rid、成件 `sha256`、签收人。
- **顺序（index）**：每段成为一个 clip（`WORK-<rid>.C00…`），保留它在原件中的序号。
- **受托剪读范围（entrusted_range）**：记录该段在拼接原件中的累计字节起止，剪读不能越过受托范围。
- **迟到真段定位**：`locate --data ...` 按内容哈希找回原件；同一段文字若来自两张独立单，会列出**两个**独立条目，绝不按显示名合并。
- 重新导入同一成件是幂等确认（`idempotent=true`），不会产生第二个 work。

### 节目、成品与真正播放入口

`create-program` 固定三件事：**允许的来源作品**、**输出模式**（`segmented`/`whole`）、**校对工位**列表。

- `build`/`blend` 交出能按顺序播放的片段清单（`clip_ids`/`blocks`）和**模拟画面**（每帧一段短字符串，外加不超过 4×4 的小图格）。
- 开头同名而出处不同的材料被挡在不适用的成品外：同一成品里选中的片段若共用开头名却落到多个来源 work，返回 `PROVENANCE_BLOCKED`（退出码 9），文字逐字相同也不放行。
- 获准的两段可用 `blend` 办成一次拼读（一次有序阅读）。
- 每个校对工位都通过 `proof` 后成品才 `proofed`；之后还要对具体终端 `grant` 才能播放。
- `play` 是**唯一真正播放入口**，每次都重新核对：来源仍被批准、已过全部校对、终端代际支持该输出模式、持有播放授权；任一不满足返回 `PLAYBACK_DENIED`（退出码 10）并给出 `reason`。
- `change-source` 只换节目侧批准的来路：既有成品保留其片段，但来路被收回后播放入口立即以 `origin_revoked` 拒绝；重新批准后无需重建即可再播。
- `revoke-playback` 只收回**某一台终端**对某成品的播放权限，其他终端不受影响；变化同样只在 `play` 入口核验。
- 每个成品带 `version_sha256`（由节目、模式、有序片段哈希与补片决定）；补片后是新版本，旧版本与旧授权保持不变。

### 补片通道：一场只收一次，旧机/新机各取所能

- `accept-patch` 对一个节目会话**至多接受一段**相邻可选讲解；第二段返回 `PATCH_ALREADY_ACCEPTED`（退出码 11）。
- 旧机（`legacy`）只有 `whole` 读法（读整片/整张兼容片）；新机（`modern`）另有 `segmented` 读法。
- 二选一交付可播短课（见 `baseline_checks/lesson_delivery.py`，两法都实际产出并核验）：
  - **办法 A**：为旧机赶制一份已校对的 `whole` 兼容短课片，旧机经 `play` 可播；
  - **办法 B**：在台上拼已证短课并 `--include-patch` 尽量兑现附讲（`segmented`），新机可播三段；旧机即使被授权也因 `mode_unsupported` 读不了分段片。

```bash
python3 baseline_checks/provenance_desk.py   # 同名异源拦截、拼读、来路/授权经播放入口核变化、补片一次
python3 baseline_checks/lesson_delivery.py   # 旧机整片 / 新机分段、补片一次与可核版本
```

## 测试

```bash
python3 -m unittest discover -s tests -v
```

测试全部使用临时目录，并包含真实子进程并发争抢单格的用例。

## 文件

```text
anon_station/
├── cli.py          # argparse JSON/人类可读命令层
├── channels.py     # 本地模拟通道往返见证与核对
├── service.py      # 预约、迁移、幂等写段、交付、清格、TTL
├── store.py        # 文件锁、原子 JSON、本地状态初始化
├── security.py     # HMAC token、指纹、0600 私钥/领位条
└── errors.py
production_desk/
├── cli.py          # 制作台命令层（desk-init/import/locate/program/build/blend/proof/grant/play/...）
├── registry.py     # 已签收成件导入、可核 work/clip/剪读范围、迟到段定位、终端注册
├── production.py   # 节目规则、同名异源拦截、成品与模拟画面、校对、授权与真正播放入口、补片
├── store.py        # 制作台文件锁与原子 JSON
└── errors.py
baseline_checks/
├── transfer.py            # 正常换线续写同一张领位条并真正交付
├── occupancy.py           # 半件占格直到 reap
├── provenance_desk.py     # 全件已签≠同源；同名异源拦截、拼读、来路/授权、补片一次
└── lesson_delivery.py     # 旧机整片/新机分段、补片通道与可核版本
demo.py             # 题目情景的端到端断言演示
tests/              # unittest 行为、并发与制作台测试
```
