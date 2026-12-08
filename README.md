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

## 测试

```bash
python3 -m unittest discover -s tests -v
```

测试全部使用临时目录，并包含真实子进程并发争抢单格的用例。

## 校阅检索台（review_desk）：委托外借、缩权与翻页

上传柜回答“谁能把件交进来”，**校阅检索台**回答“哪名外勤此刻能看哪些已投递成件、按什么顺序看、翻到了哪里”。两台各有各的文件锁与状态目录，检索台只通过上传柜自己的哈希与换线记录核来源，从不直接改柜内状态。

### 可阅片段从哪里来

- 只有上传柜中 `delivered` 且 `deliveries/` 成件文件哈希与 `package_sha256` 一致的件才能进目录；半件、占位、逾期件一律不可阅。
- 每件保留单号（rid）、合法换线链（`reserved` + 持票 `migrated` 事件，断链或无授权证明直接拒收）、每段 `segment_sha256`；影像正文不回吐，用“合成影像短说明”代替。
- 片名只能来自柜台登记的别名（`register-alias`）、单号和签收人；一个别名同一时间只能指一个单号。

### 委托与在场职务

- 外勤先 `register` 上岗取得私密 token；阅卷范围在每次 `open-commission` 时按 rid 清单单独授予，随委托调整。
- `narrow` 只收窄不扩大（传入清单外的 rid 报 `DESK_VALIDATION_ERROR`）；`replace-officer` 在范围不变时换阅卷职务，旧职务的游标立即失效。
- 委托有 TTL，过期后任何检索都报 `COMMISSION_EXPIRED`。

### 检索、游标与页尾

- `search` 返回首页命中、摘要、分面（通道/片段计数）和游标；`next-page` 凭游标续页。**游标不授权**，每次翻页都重新核对在场身份与当前外借范围。
- 顺序固定为索引位次（无索引时为投递时间 + 单号），与查询词无关；换任何未授权片名，命中、顺序、页尾提示都不动。
- 缩权落在两次翻页之间时：已承诺页的位置保持不变，被收回的 rid 在续页中以 `revoked_loans`/`revoked_notice` 明确告知，且新搜索再也命中不到。
- 游标下若顺序、内容指纹或索引代际发生变化，分别报 `CURSOR_ORDER_DRIFT` / `CURSOR_CONTENT_DRIFT` / `CURSOR_INDEX_DRIFT`，要求重开检索，绝不静默混页。
- 页尾用 `has_next_page` 与中文 `end_of_results_hint`（“已到本次委托可阅范围的页尾”）显式表达。

### 今夜只重排一次索引

- `reindex` 从实时成件重建一代阅卷索引（代际 0 → 1）；第二次重排报 `REINDEX_BUDGET_EXHAUSTED`。
- 交付选择：本实现采用**逐次检索校实有效范围**——每次查询都重读上传柜并与当前外借清单求交，索引只固定顺序；因此重排额度用尽后，另一份确可阅读的旧请求用新索引、新检索照常服务，旧游标则按代际漂移规则拒绝。

```bash
python3 review_demo.py   # 18 项端到端断言，覆盖正常翻完、缩权、换职务、换词金丝雀、单次重排
```

## 文件

```text
anon_station/
├── cli.py          # argparse JSON/人类可读命令层
├── channels.py     # 本地模拟通道往返见证与核对
├── service.py      # 预约、迁移、幂等写段、交付、清格、TTL
├── store.py        # 文件锁、原子 JSON、本地状态初始化
├── security.py     # HMAC token、指纹、0600 私钥/领位条
└── errors.py
review_desk/
├── cli.py          # 检索台命令层（desk-init/register/open-commission/narrow/...）
├── catalog.py      # 从实际投递成件构建可核目录与换线链
├── service.py      # 在场职务、委托外借、单次重排、检索游标与分面
├── store.py        # 检索台独立文件锁、原子 JSON 与索引代际文件
└── errors.py
demo.py             # 上传柜题目情景的端到端断言演示
review_demo.py      # 检索台委托/缩权/翻页/重排的端到端断言演示
tests/              # unittest 行为与并发测试（共 22 个）
reference-tree/     # 旧提交的 Git worktree 对照树（git worktree，非仓库内副本）
```
