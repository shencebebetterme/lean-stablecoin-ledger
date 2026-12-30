# Lean Stablecoin Ledger · 稳定币商户对账

[English](README.md) · [接入 RPC 与 SQL 导出](docs/rpc.zh-CN.md) · [归一化记录格式](docs/profile.zh-CN.md) · [LeanFactory](https://github.com/shencebebetterme/LeanFactory) · [Apache-2.0](LICENSE)

**五次提交后，每笔订单的余额都正确。两笔等额收款仍然记错了订单。**

同一个付款人分别向两个订单的专属地址转入 1,000,000 个最小单位。第二笔付款的通知先到。有缺陷的 SQLite 程序按付款人和金额依次分配，先把它记给了订单 4101。实际收款地址属于 **4102**。另一笔等额收款使这次错误在所有余额对账中都没有显现。

我们用 Ganache 本地链跑了两套合约，分别是[基于 OpenZeppelin 的 ERC-20](contracts/CheckoutToken.sol) 和[通过 FiatTokenProxy 使用的 Circle FiatTokenV2_2](scripts/circle.mjs)。故障是故意注入[商户匹配逻辑](scripts/merchant.py)的。两套资产都是六位小数的测试代币，不涉及真实资金、公共链或发行方服务。

## 对账客户导出文件

准备独立订单登记表、规范链的 JSON-RPC 区块头与交易回执、代币余额读数、账务分录和逐单余额。[接入指南](docs/rpc.zh-CN.md)说明 CSV 与只读 SQLite 备份两种输入方式。复验只需 Lean 4.35.0 和 Python 3.11+ 标准库，无需连接 RPC、提供私钥或安装 Node。

```sh
lake build
out=$(mktemp -d)
python3 -S scripts/from_rpc.py examples/rpc/circle "$out/audit"
python3 -S scripts/from_rpc.py examples/rpc/circle "$out/audit" --verify
```

[Circle 样例](examples/rpc/circle/)用一笔交易支付两个订单，日志索引分别为 0 和 1。重组后同一笔交易进入另一个区块。随后退款 0.250001，两个收款地址余额分别为 **0.984566** 和 **1.234567**。[另一份 SQL 分录](examples/rpc/controls/circle-by-amount.csv)在五次提交中逐单余额完全相同，但两笔付款的归属都错了。

退出码 0 表示已结算且对账通过，1 表示已证明存在差异，2 表示输入或工具错误，3 表示待处理。请读取最外层判定。证据齐全但确认次数不足时，当前账本仍然可能正确。[原生回执证明](StablecoinLedger/Rpc.lean)保留完整交易顺序和原始日志位置。大窗口会显式报告筛选范围。

## 复验归一化记录

安装[指定的 Lean 4.35.0](lean-toolchain) 和 Python 3.11+，在仓库根目录执行。离线复验无需联网、Node.js 或第三方 Python 库。

```sh
lake build
python3 -S scripts/verify.py examples/good.json
python3 -S scripts/verify.py examples/bad.json  # 预期退出码 1
python3 -S scripts/contrast.py examples/circle/good.json examples/circle/bad.json
```

在[反例](examples/bad.json)中找到从零编号的 `frame: 1`，即第二次提交。`journal` 诊断指出了交易哈希以 `0xd563e254` 开头的那笔收款。订单 4101 下多了一条该交易的分录，4102 下少了一条。两处数量不等式都由 Lean 内核复验。一次原子提交内可以合法调整分录次序。

| 提交编号 | 链上或服务状态 | 4101 链上余额 | 4102 链上余额 | 4101 账本余额 | 4102 账本余额 |
|---|---|---:|---:|---:|---:|
| 0 | 首笔收款只有一次确认 | 1,000,000 | 0 | 0 | 0 |
| 1 | 两笔均已确认，第二笔通知先到 | 1,000,000 | 1,000,000 | 1,000,000 | 1,000,000 |
| 2 | 链重组，两笔原交易在其他区块重新入链 | 1,000,000 | 1,000,000 | 1,000,000 | 1,000,000 |
| 3 | 退款已上链，等待第二次确认 | 750,000 | 1,000,000 | 1,000,000 | 1,000,000 |
| 4 | 退款已确认 | 750,000 | 1,000,000 | 750,000 | 1,000,000 |

正常和故障两次运行完全共用上表。提交 2 的冲正和重新入账还修复了之前的错误，单看最终状态无法识别。两份 JSON 只有两条收款分录及其冲正分录中的四个订单号不同。[联合证明](scripts/contrast.py)只抹去分录的订单号，验证其他数据完全相等，进而证明没有任何仅使用剩余信息的布尔判定器能对所有记录正确裁定完整性质。

| OpenZeppelin 实测 | Circle 实测 | 确认条件和结果 |
|---|---|---|
| [baseline](examples/baseline.json) | [baseline](examples/circle/baseline.json) | 一次确认，没有通知，靠扫描补齐两笔收款 |
| [good](examples/good.json) | [good](examples/circle/good.json) | 两次确认，五次提交、七条分录、十四条通知 |
| [alternate](examples/alternate.json) | [alternate](examples/circle/alternate.json) | 三次确认，六次提交、五条分录 |
| [bad](examples/bad.json) | [bad](examples/circle/bad.json) | 两次确认，余额相同，第二次提交交叉记账 |

## 保存证书和重新核验

```sh
out=$(mktemp -d)
python3 -S scripts/verify.py examples/good.json --write "$out/Good.lean"
python3 -S scripts/verify.py examples/good.json --verify "$out/Good.lean"
python3 -S scripts/contrast.py examples/good.json examples/bad.json --write "$out/Pair.lean"
python3 -S scripts/contrast.py examples/good.json examples/bad.json --verify "$out/Pair.lean"
```

单份记录返回 **0** 表示通过，**1** 表示内核证实了违例，**2** 表示记录格式、证书匹配或工具出错。`--write` 和 `--verify` 都保留原判定，包括退出码 1 的反例。写入目标必须是新文件。联合证明命令在对照成功时返回 0，出错时返回 2。两个脚本都在内存中重新生成源码并逐字节核对，只将重新生成的源码交给 `lean --trust=0`。即使只调整 JSON 的空白符，也需要重新签发。

## Lean 可以证明什么

[入口定理](StablecoinLedger.lean)给出了检查器的可靠性 `sound` 和完备性 `complete`。检查器比较相邻链视图来核对新增分录，同时核对同一区块在所有视图中的内容。证明结论覆盖**每次提交完成后的全部历史分录**。

- [确认深度与订单匹配](StablecoinLedger/Model.lean)从相同锚点检查连续块链。`ready_iff_depth` 证明截取的前缀和按区块高度计算的确认条件一致。每条转账都必须匹配专属地址与付款人。订单只允许一次全额收款，之后可按授权限额退款。
- [跨视图一致性](tests/History.lean)由 `Valid.same_block` 保证。即使中途切换过分支，只要两次观测的区块哈希相同，高度、父区块哈希和按顺序记录的转账都必须一致。
- [账本变更](StablecoinLedger/Journal.lean)证明对消失的分录逐笔冲正、对新增的分录逐笔入账，可以把任意筛选条件下的旧净额更新为新净额。事件身份同时包含链、代币、区块哈希、交易哈希和日志序号。相同交易重新入链时，区块哈希会区分两次出现。
- [任意提交点的对账](StablecoinLedger.lean)覆盖任意事件和订单组合。达到确认要求的每条日志在净额上恰好计入一次，当前无效的键净额为零，SQLite 余额与真实分录累加结果一致。即使在单次提交中凭空增加一笔收款并立即冲正，仍会违反该批次的要求。
- [错误定位](StablecoinLedger/Diagnostics.lean)按出现次数比较分录。拒绝证书证明 `¬ Valid sample` 和首个失败类别。发生账本错配时，还会逐一证明报告里多出或缺失的分录。

## 重新采集两套真实实现

```sh
./scripts/check.sh
npm ci --ignore-scripts --no-audit --no-fund
./scripts/check.sh --capture
```

若还要复现 Circle，下载固定版本的 [v2.2.0 源码](https://github.com/circlefin/stablecoin-evm/tree/405efc100c016ed1a437063b6274b4e24ea7b8b1)。脚本先核对 SHA-256，再从内存中的压缩包读取 Solidity 文件，不会将包内容解压到磁盘。

```sh
out=$(mktemp -d)
rev=405efc100c016ed1a437063b6274b4e24ea7b8b1
curl -fLsS "https://codeload.github.com/circlefin/stablecoin-evm/tar.gz/$rev" -o "$out/circle.tar.gz"
./scripts/check.sh --circle "$out/circle.tar.gz"
```

单独保存新记录可以运行 `python3 -S scripts/capture.py "$out/oz"` 和 `python3 -S scripts/capture.py --circle "$out/circle.tar.gz" "$out/circle"`。目标目录必须尚不存在。复验环境为 Node 24.15.0、npm 11.12.1、Python 3.13.2、SQLite 3.47.1。Ganache 可能提示 µWS 原生模块不可用，随后使用 Node.js 实现。整条链在进程内运行，不监听网络端口。

[链端采集器](scripts/chain.mjs)核对部署代码，使用 viem 解码成功回执中的事件并与原始调用数据比对，另查 `eth_getLogs` 和 `balanceOf`，然后实际执行本地快照与回退。[实验程序](scripts/capture.py)对每次提交分别启动三个进程。COMMIT 前强制退出后必须没有改变。COMMIT 后强制退出模拟确认丢失。第三个进程重试，检查分录、有效记录和余额完全不变。

[离线 SQLite 回归测试](tests/check.py)从空数据库开始，此时两笔付款和一笔退款均已确认，商户只收到两次相同的退款通知。程序补扫出两笔付款，先入账再退款。视图退回锚点后，三笔分录全部冲正。再次切回原分支并打乱通知顺序，逐单余额恢复正确。每一步都会立即重试并检查数据库是否保持不变。

`--capture` 逐字节比较四份 OpenZeppelin 记录。`--circle` 还会重新编译并部署 Circle 的实现、依赖库和代理，再核对另外四份记录。所有本地实验依赖都锁定在 [package-lock.json](package-lock.json) 中。Circle 使用的旧版本编译器和库与该发行版配套。

## 适用范围

本项目的商户策略比 [ERC-20 标准](https://eips.ethereum.org/EIPS/eip-20)更严格。假设每个订单使用新地址，初始余额为零，所选订单的回执完整有序。确认深度是业务策略。节点回答、规范链的选择、RPC 与 SQL 导出的完整性，以及订单登记的真实性仍需信任。证明只覆盖给定记录，不验证共识、发行方、断电持久性、代币储备或线上服务。接入前请阅读[记录格式与信任边界](docs/profile.zh-CN.md)。
