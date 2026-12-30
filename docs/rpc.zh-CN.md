# 用 JSON-RPC 与商户账务导出核验到账记录

[English](rpc.md) · [可直接运行的目录](../examples/rpc/circle/) · [导入器](../scripts/from_rpc.py) · [原生回执定理](../StablecoinLedger/Rpc.lean)

适用于小批量专属收款地址。一次核对三个问题。每笔转账属于哪张订单，每次提交后的分录与余额是否正确，所有相关转账是否达到规定的确认次数。离线复验无需联网、签名交易、提供私钥或写入业务数据库。原始文件与证据都包含地址和订单信息，请在本地妥善保管。

## 先跑通正反例

在仓库根目录使用[固定版 Lean](../lean-toolchain) 和 Python 3.11+。样例来自本地 EVM 合约，资金为测试单位。

```sh
lake build
out=$(mktemp -d)
python3 -S scripts/from_rpc.py examples/rpc/circle "$out/accepted"
python3 -S scripts/from_rpc.py examples/rpc/circle "$out/accepted" --verify
cp -R examples/rpc/circle "$out/crossed"
cp examples/rpc/controls/circle-by-amount.csv "$out/crossed/journal.csv"
python3 -S scripts/from_rpc.py "$out/crossed" "$out/rejected"  # 预期退出 1
python3 -S scripts/from_rpc.py examples/rpc/circle-duplicate "$out/duplicate"  # 预期退出 1
```

`crossed` 的首次错误在第 1 帧，即第二次提交。同一笔交易的第 0 条日志属于订单 4102，第 1 条日志属于订单 4101。另一套 SQLite 查询按付款人和金额配单，调换了归属。查看 `ledger.discrepancy.extra` 和 `missing`，可以定位区块、交易、日志索引和订单号。`circle-duplicate` 则向已付订单再次全额转账。代币合约接受了交易，但同一订单收到两笔付款，违反了商户策略。

## 看最外层判定

| 退出码 | status | 含义 |
|---|---|---|
| 0 | `accepted` | 所有提交均对账成功，每单都有达到确认深度的全额付款，退款等相关转账也已全部确认。 |
| 1 | `rejected` | 内核已证明当前记录违反策略。查看 `ledger.frame`、`ledger.reason` 和可能出现的差异分录。 |
| 2 | 输入或工具错误 | 文件损坏、证据自相矛盾、超限、工具不可用或证书不匹配。未得到可接受的判定。 |
| 3 | `pending` | `verified=true` 时，已提交部分对账成功，原因可能为确认次数不足 `confirmations`、尚未付款 `unseenOrder` 或付款所在分支已撤销 `orphaned`。`verified=false` 时，须按 `detail` 补齐缺失证据。 |

账本正确时仍可能尚未入账。已全额退款也可能对账成功。请检查各订单的 `state`、`posted` 和 `wallet`，金额均为代币最小单位。`accepted` 只表示本批次账务闭合，不证明可支取性、法定最终性或发行方储备，也不授权重复入账。

输出目录须为新目录。证据齐全时生成以下文件。

- `trace.json` 保存归一化记录。[普通付款格式](profile.zh-CN.md)保持不变。直接铸币使用 `stablecoin-ledger/mint/1`。
- `Proof.lean` 保存账本证书。执行 `python3 -S scripts/verify.py "$out/accepted/trace.json" --verify "$out/accepted/Proof.lean"` 可独立复验证书。此命令只核对账本一致性。
- `Evidence.lean` 用 SHA-256 绑定四份原始文件、归一化记录和账本证书，同时包含有类型的区块头、回执、日志、余额、小数金额，以及投影、范围和结论的证明。
- `report.json` 包含最外层判定、账本诊断、文件摘要、逐单事件键、已离开当前分支的历史记录和确认次数。关键证据缺失时只生成该报告。

核验存档时运行 `from_rpc.py INPUT_DIR OUTPUT_DIR --verify`。程序逐字节比较全部输出，仅执行本地重新生成的 Lean 源码。JSON 空格或 CSV 换行变化也会导致不匹配。存档时请同时保留仓库版本和工具链。

## 准备四份 UTF-8 文件

### 1. 独立订单登记表

从[示例 policy.json](../examples/rpc/circle/policy.json)了解格式。订单要从独立业务系统读取，不能反向用待检查的转账填充。准确提供下表字段。

| 字段 | 要求 |
|---|---|
| `version`、`kind` | 版本为整数 1。类型取 `payment` 或 `mint`。 |
| `chainId`、`token`、`decimals` | 正 EVM 链 ID、20 字节代币地址、0–18 位代币小数精度。精度须与锚点的 `decimals()` 结果相同。 |
| `anchorHeight`、`anchorHash`、`confirmations` | 共同起点高度和哈希、正确认次数。交易所在区块算一次。锚点的收款地址余额和账本均须为空。 |
| `orders` | 1–8 笔，包含互异的正整数 `id`、互异的非零收款地址 `deposit`、付款人 `payer`、十进制字符串 `due` 和 `refundCap`。 |

普通付款人必须是非零地址，且不在收款地址集合中。只允许一次全额付款，随后可在累计限额内向原付款人退款。直接铸币的付款人必须是零地址，退款上限为零。[MintValid.distinct](../StablecoinLedger/Rpc.lean) 证明这两种策略互斥。铸币事件本身无法确认桥接订单及 CCTP 来源，需要另行核对源链、登记资产与完整的订单及回执对应关系。

### 2. 规范链 RPC 观测

单次提交采用[单个视图](../examples/rpc/mint/views.json)，多次提交采用[视图列表](../examples/rpc/circle/views.json)，后者顶层唯一字段为 `views`。每帧从共同锚点之后开始，按高度递增提供直到当时链头的全部区块，包含空块。`blocks` 为空表示回到锚点。重组时保留原分支和替代分支。事件键包含链、代币、区块哈希、交易哈希及块内日志索引。

| 每帧字段 | 原始观测 |
|---|---|
| `chainId` | `eth_chainId` 返回的十六进制数量。 |
| `anchor`、`blocks` | `eth_getBlockByNumber(height, false)` 的原始结果。保留 `number`、`hash`、`parentHash` 和有序交易哈希列表 `transactions`。 |
| `receipts` | 列出区块中每笔交易的 `eth_getTransactionReceipt`，包括失败或无关交易。保留全部日志、合约地址、主题、数据、区块与交易位置。 |
| `transactions` | 可选。若提供，则须包含完整的 `eth_getTransactionByHash` 结果，且位置逐笔吻合。合约内部调用也能发出转账事件。 |
| `decimals` | 包含 `token`、锚点 `blockHash` 和在锚点调用 `eth_call decimals()` 得到的 `result`。 |
| `balances` | 每个收款地址在锚点和链头的 `balanceOf` 读数。每条提供 `blockNumber`、`blockHash`、`token`、`account` 和 `eth_call` 的 `result`。锚点等于链头时只需一条。若提供中间区块读数，会额外检查转账净变化。 |

用小写前缀 `0x` 和十六进制数字，数量采用最短编码。地址为 20 字节，哈希、主题及余额调用结果均为 32 字节，保留 ABI 补零。支持方法结果原值或 JSON-RPC 2.0 结果封装。节点错误或 null 结果记为待处理，缺失回执不能填成空日志。验证器核对交易所属区块、块内全局日志顺序和成功状态。规范回执中不接受已移除日志。若节点省略可选的 `removed`，仅在匹配的规范区块和回执内视为有效。

对所选代币，保留发送方或接收方为商户收款地址的全部 Transfer。与这些地址无关的独立手续费不会计入订单。缺少交易回执或必需余额时暂停判定。完整导出的商户账本少了一笔应记分录，则属于可证明的账务错误。

### 3. 账务增量与 4. 逐单余额

每个视图都要从同一数据库快照导出 [journal.csv](../examples/rpc/circle/journal.csv) 和 [balances.csv](../examples/rpc/circle/balances.csv)。表头和字段顺序如下。

```csv
view,chain_id,token,block_hash,tx_hash,log_index,order_id,delta
```

```csv
view,order_id,balance
```

- `view` 从 0 开始。逐行导出这一帧实际新增的分录，不要事先去重或改写订单号。冲正使用原始事件键并将原金额取反。无变化的帧无需分录，但每帧每单都要提供余额，金额为零也要保留。
- 编号和索引是无符号十进制整数。金额是以整枚代币为单位的十进制文本，六位精度时可写 `1.234567` 或 `-0.250001`。负数可以是退款或冲正。拒绝多余精度、科学计数法、分组符、舍入和负零。缩放后 SQL 整数必须在有符号 int64 范围内。链上余额为 uint256。
- 该策略不支持拆分付款、共享收款地址、无关收支、非零期初收款余额、弹性供应或转账税。涉及收款地址的零额转账也会违反策略。

**使用 SQLite 备份。** 若采用[样例数据库结构](../scripts/merchant.py)，请按提交时间排列已独立完成检查点的只读备份，每帧一份，不包含 WAL 或 journal 附属文件。同时提供独立的登记表和链上视图。[导出工具](../scripts/export_sqlite.py)在生成增量和余额前检查登记表及全部历史分录前缀，读取的金额为整数最小单位。不要把在线数据库路径交给该命令。

```sh
python3 -S scripts/export_sqlite.py policy.json views.json "$out/input" cut0.sqlite cut1.sqlite
python3 -S scripts/from_rpc.py "$out/input" "$out/proof"
```

其他数据库可直接导出等价 CSV。限定同一批收款窗口，保留完整事件身份，四份文件须描述同一业务过程。不要用待核验的事件反推商户实际分录。

## 内核证明和外部假设

[Bound.observed](../StablecoinLedger/Rpc.lean) 把筛出的转账关联到成功回执、所属区块、交易位置、原始日志索引、代币、转账双方和整数金额。`Bound.exact_entry` 证明小数分录的精确缩放。`settle` 为每单找到原生付款事件，证明该事件对本单准确贡献应付金额，对其他订单贡献零。退款有各自独立的事件键。`Accounted.uncredited` 证明不在确认前缀中的事件键，其累计分录净额为零。[有类型的反例](../tests/Rpc.lean)保留余额、订单号和每笔金额，把两个收款事件归到同一个日志索引，证明这种账本不成立。

每次输入允许 1–8 帧，每帧最多 32 个区块、16 条相关转账和 32 条新增分录。全部视图累计不超过 2,048 份回执和 8,192 条日志，重复观测也计数。`views.json` 上限 32 MiB，其余单文件上限 4 MiB。Lean 重放另有资源限制。[规模测试](../tests/rpc_scale.py)在三个区块中保留两份本地铸币回执，加入合成的无关交易。

在回执不超过 128 份且日志不超过 512 条时，Lean 检查每份回执和每条日志的有类型字段。更大窗口中，Python 适配器遍历全部交易和日志，筛出涉及登记地址的事件。Lean 保留**完整有序的区块交易哈希列表**、逐笔日志总数和筛出的原生事件位置，检查每个保留索引是否落在对应交易的日志区间。证据会核对 `allReceipts`、`receipts`、`logs`、`kernelReceipts` 与 `kernelLogs`。当 `allReceipts=false` 时，筛选未遗漏相关事件这一点依赖 Python 适配器。

节点选择的分支、区块头真实性、观测完整性、代币及订单登记和 SQL 快照仍需信任。JSON、CSV、ABI 的语法、位宽和部分跨来源检查在 Lean 之外完成。额外的回执字段和非单字长的事件负载通过文件字节摘要绑定。逐单状态文字由 Python 生成。本项目不证明共识、外部数据源、稳定币储备或线上服务的正确性。

## 重新采集本地样例

按[仓库说明](../README.zh-CN.md)安装锁定的开发依赖。[批量付款合约](../contracts/BatchCheckout.sol)在同一次 Ganache 交易中调用两次 `transferFrom`。[采集脚本](../scripts/rpc_chain.mjs)把完整区间扫描与回执逐项比较，切换分支，并在链上执行退款和重复支付。商户使用 SQLite 并从只读备份导出。

```sh
python3 -S scripts/capture_rpc.py "$out/live"
python3 -S scripts/capture_rpc.py --circle /path/to/circle.tar.gz "$out/fiat"
./scripts/check.sh --circle /path/to/circle.tar.gz
```

桥接样例使用 [lean-cctp 本地采集器](https://github.com/shencebebetterme/lean-cctp/blob/main/scripts/capture_rpc.mjs)。在相邻仓库安装固定 EVM 依赖及合约源码后，运行 `./scripts/check.sh --mint ../lean-cctp` 重采两种目标代币实现。也可直接用以下离线命令演示确认不足和分支撤销。

```sh
python3 -S scripts/capture_mint.py examples/rpc/mint/views.json "$out/wait" --pending
python3 -S scripts/from_rpc.py "$out/wait" "$out/wait-proof"  # 预期退出 3
python3 -S scripts/capture_mint.py examples/rpc/mint/views.json "$out/reorg" \
  --rollback examples/rpc/controls/rollback.json
python3 -S scripts/from_rpc.py "$out/reorg" "$out/reorg-proof"  # 预期退出 3
```

演练工具只构造测试账本。核验客户记录时，请使用独立导出的实际账务数据。
