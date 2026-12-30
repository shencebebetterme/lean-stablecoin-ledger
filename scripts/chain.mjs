// One deterministic in-process Ganache chain. No network provider or private keys.
import { strict as assert } from 'node:assert'
import { readFileSync } from 'node:fs'
import ganache from 'ganache'
import solc from 'solc'
import { decodeEventLog, encodeFunctionData, numberToHex } from 'viem'

const root = new URL('../', import.meta.url)
const read = path => readFileSync(new URL(path, root), 'utf8')
const deps = JSON.parse(read('package.json')).devDependencies
for (const pkg of ['ganache', 'viem', 'solc', '@openzeppelin/contracts']) {
  assert.equal(JSON.parse(read('node_modules/' + pkg + '/package.json')).version, deps[pkg])
}
const artifact = JSON.parse(solc.compile(JSON.stringify({
  language: 'Solidity',
  sources: { 'CheckoutToken.sol': { content: read('contracts/CheckoutToken.sol') } },
  settings: {
    evmVersion: 'shanghai', optimizer: { enabled: true, runs: 200 },
    outputSelection: { '*': { '*': ['abi', 'evm.bytecode.object', 'evm.deployedBytecode.object'] } },
  },
}), {
  import(path) {
    assert(/^@openzeppelin\/contracts\/[A-Za-z0-9_/-]+\.sol$/.test(path))
    return { contents: read('node_modules/' + path) }
  },
}))
for (const e of artifact.errors ?? [])
  if (e.severity === 'error') throw Error(e.formattedMessage)
assert(process.argv.length === 2 || (process.argv.length === 3 && process.argv[2] === '--circle'))
const circle = process.argv[2] === '--circle' ? await import('./circle.mjs') : null
const { abi: localAbi, evm } = artifact.contracts['CheckoutToken.sol'].CheckoutToken
const abi = circle?.abi ?? localAbi
const callData = (functionName, ...args) => encodeFunctionData({ abi, functionName, args })
const provider = ganache.provider({
  chain: { chainId: 31337, hardfork: 'shanghai', time: new Date('2025-01-01T00:00:00Z') },
  miner: { timestampIncrement: 1 },
  wallet: { deterministic: true, totalAccounts: 4 },
  logging: { quiet: true },
})
const rpc = (method, ...params) => provider.request({ method, params })
const block = n => rpc('eth_getBlockByNumber', numberToHex(n), false)
const mine = () => rpc('evm_mine')

async function record() {
  const [payer, admin, first, second] = await rpc('eth_accounts')
  const chainId = Number(await rpc('eth_chainId'))
  assert.equal(chainId, 31337)
  async function send(tx) {
    const hash = await rpc('eth_sendTransaction', { gasPrice: '0x77359400', gas: '0x230000', ...tx })
    const receipt = await rpc('eth_getTransactionReceipt', hash)
    assert.equal(receipt.transactionHash, hash)
    assert.equal(receipt.status, '0x1')
    return receipt
  }
  async function localFixture() {
    const anchor = await send({ from: payer, data: '0x' + evm.bytecode.object })
    const token = anchor.contractAddress
    assert.equal(await rpc('eth_getCode', token, 'latest'), '0x' + evm.deployedBytecode.object)
    return { token, anchor }
  }
  const { token, anchor } = circle ? await circle.deploy(send, rpc, payer, admin) : await localFixture()
  async function readAt(n, method, ...args) {
    const raw = await rpc('eth_call', { to: token, data: callData(method, ...args) }, numberToHex(n))
    assert.match(raw, /^0x[0-9a-f]{64}$/)
    const value = Number(raw)
    assert(Number.isSafeInteger(value), 'this local fixture requires exactly representable quantities')
    return value
  }
  const orders = [
    { id: 4101, payer, deposit: first, due: 1000000, refundCap: 250000 },
    { id: 4102, payer, deposit: second, due: 1000000, refundCap: 0 },
  ]
  const balances = n => Promise.all(orders.map(o => readAt(n, 'balanceOf', o.deposit)))
  const anchorHeight = Number(anchor.blockNumber)
  const anchorHash = anchor.blockHash
  assert.deepEqual(await balances(anchorHeight), [0, 0])
  assert.equal(await readAt(anchorHeight, 'decimals'), 6)
  const pay = (from, to, units) =>
    send({ from, to: token, data: callData('transfer', to, BigInt(units)) })

  // Read a complete branch while it exists. This fixture deliberately mines
  // at most one successful direct token transfer per block.
  async function snapshot() {
    const height = Number(await rpc('eth_blockNumber'))
    const blocks = []
    const receipts = []
    let parent = anchorHash
    for (let n = anchorHeight + 1; n <= height; n++) {
      const header = await block(n)
      assert.equal(Number(header.number), n)
      assert.equal(header.parentHash, parent)
      assert(header.transactions.length <= 1)
      const transfers = []
      for (const txHash of header.transactions) {
        const tx = await rpc('eth_getTransactionByHash', txHash)
        const r = await rpc('eth_getTransactionReceipt', txHash)
        assert.equal(r.status, '0x1')
        assert.equal(r.to, token)
        assert.equal(r.logs.length, 1)
        const log = r.logs[0]
        for (const obj of [log, r, tx]) {
          assert.equal(obj.blockHash, header.hash)
          assert.equal(obj.blockNumber, header.number)
          assert.equal(obj.transactionIndex, '0x0')
        }
        assert.equal(r.transactionHash, txHash)
        assert.equal(log.transactionHash, txHash)
        assert.equal(log.address, token)
        assert.equal(log.logIndex, '0x0')
        const { eventName, args } = decodeEventLog({ abi, ...log, strict: true })
        assert.equal(eventName, 'Transfer')
        assert.equal(args.from.toLowerCase(), tx.from)
        assert.equal(callData('transfer', args.to, args.value), tx.input)
        const { address, topics, data } = log
        transfers.push({ address, txHash, logIndex: Number(log.logIndex), topics, data })
        receipts.push(log)
      }
      blocks.push({ height: n, hash: header.hash, parent, transfers })
      parent = header.hash
    }
    const scan = await rpc('eth_getLogs', {
      address: token, fromBlock: numberToHex(anchorHeight + 1), toBlock: numberToHex(height),
    })
    assert.deepEqual(scan, receipts)
    return { blocks, wallet: await balances(height) }
  }

  const fork = await rpc('evm_snapshot')
  const oldA = await pay(payer, first, orders[0].due)
  const pending = await snapshot()
  const oldB = await pay(payer, second, orders[1].due)
  await mine()
  const original = await snapshot()
  assert.deepEqual(original.wallet, [1000000, 1000000])

  assert.equal(await rpc('evm_revert', fork), true)
  assert.equal((await block(anchorHeight)).hash, anchorHash)
  for (const old of [oldA, oldB])
    assert.equal(await rpc('eth_getTransactionReceipt', old.transactionHash), null)
  await mine()
  const newA = await pay(payer, first, orders[0].due)
  const newB = await pay(payer, second, orders[1].due)
  for (const [old, current] of [[oldA, newA], [oldB, newB]]) {
    assert.equal(old.transactionHash, current.transactionHash)
    assert.notEqual(old.blockHash, current.blockHash)
  }
  await mine()
  const adopted = await snapshot()
  await pay(first, payer, orders[0].refundCap)
  const refundPending = await snapshot()
  await mine()
  const settled = await snapshot()
  await mine()
  const deeper = await snapshot()
  assert.deepEqual(deeper.wallet, [750000, 1000000])
  return {
    policy: { chainId, token, anchorHeight, anchorHash, orders },
    snapshots: { pending, original, adopted, refundPending, settled, deeper },
  }
}

try {
  process.stdout.write(JSON.stringify(await record()) + '\n')
} catch (error) {
  console.error(error)
  process.exitCode = 1
} finally {
  await provider.disconnect()
}
