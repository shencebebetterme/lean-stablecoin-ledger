// Capture provider results verbatim from an isolated, in-process chain.
// Do not substitute a remote provider or request real accounts.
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
const names = ['BatchCheckout', 'CheckoutToken']
const sources = Object.fromEntries(names.map(name =>
  [name + '.sol', { content: read('contracts/' + name + '.sol') }]))
const compiled = JSON.parse(solc.compile(JSON.stringify({
  language: 'Solidity', sources,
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
for (const e of compiled.errors ?? [])
  if (e.severity === 'error') throw Error(e.formattedMessage)
assert(process.argv.length === 2 || (process.argv.length === 3 && process.argv[2] === '--circle'))
const circle = process.argv[2] === '--circle' ? await import('./circle.mjs') : null
const [batch, local] = names.map(name => compiled.contracts[name + '.sol'][name])
const provider = ganache.provider({
  chain: { chainId: 31337, hardfork: 'shanghai', time: new Date('2025-01-01T00:00:00Z') },
  miner: { timestampIncrement: 1 },
  wallet: { deterministic: true, totalAccounts: 4 },
  logging: { quiet: true },
})
const rpc = (method, ...params) => provider.request({ method, params })
const header = n => rpc('eth_getBlockByNumber', numberToHex(n), false)
const mine = () => rpc('evm_mine')
const calldata = (functionName, ...args) =>
  encodeFunctionData({ abi: circle?.abi ?? local.abi, functionName, args })

async function send(tx) {
  const hash = await rpc('eth_sendTransaction', { gasPrice: '0x77359400', gas: '0x230000', ...tx })
  const receipt = await rpc('eth_getTransactionReceipt', hash)
  assert.equal(receipt.transactionHash, hash)
  assert.equal(receipt.status, '0x1')
  return receipt
}

async function deploy(artifact, from) {
  const tx = await send({ from, data: '0x' + artifact.evm.bytecode.object })
  assert.equal(await rpc('eth_getCode', tx.contractAddress, 'latest'),
    '0x' + artifact.evm.deployedBytecode.object)
  return tx.contractAddress
}

async function record() {
  const chainId = await rpc('eth_chainId')
  assert.equal(chainId, '0x7a69')
  const [payer, admin, first, second] = await rpc('eth_accounts')
  const token = circle ? (await circle.deploy(send, rpc, payer, admin)).token : await deploy(local, payer)
  const checkout = await deploy(batch, payer)
  const units = 1234567
  const cap = 250001
  const orders = [
    { id: 4101, payer, deposit: first, due: units, refundCap: cap },
    { id: 4102, payer, deposit: second, due: units, refundCap: 0 },
  ]
  const approval = await send({ from: payer, to: token, data: calldata('approve', checkout, BigInt(2 * units)) })
  const anchor = await header(Number(approval.blockNumber))
  const readAt = (block, name, ...args) =>
    rpc('eth_call', { to: token, data: calldata(name, ...args) }, block.number)
  const decimals = { token, blockHash: anchor.hash, result: await readAt(anchor, 'decimals') }
  assert.equal(Number(decimals.result), 6)
  const payment = () => send({ from: payer, to: checkout,
    data: encodeFunctionData({ abi: batch.abi, functionName: 'pay',
      args: [token, second, first, BigInt(units)] }) })
  const transfer = (from, to, amount) =>
    send({ from, to: token, data: calldata('transfer', to, BigInt(amount)) })

  async function snapshot() {
    const blocks = [], transactions = [], receipts = [], balances = []
    const tip = Number(await rpc('eth_blockNumber'))
    let at = anchor
    for (let i = Number(anchor.number) + 1; i <= tip; ++i) {
      const block = await header(i)
      assert.equal(block.parentHash, at.hash)
      blocks.push(block)
      for (const hash of block.transactions) {
        const tx = await rpc('eth_getTransactionByHash', hash)
        const receipt = await rpc('eth_getTransactionReceipt', hash)
        assert.equal(tx.blockHash, block.hash)
        assert.equal(receipt.blockHash, block.hash)
        transactions.push(tx)
        receipts.push(receipt)
      }
      at = block
    }
    const scan = await rpc('eth_getLogs', {
      address: token, fromBlock: numberToHex(Number(anchor.number) + 1), toBlock: at.number,
    })
    assert.deepEqual(scan, receipts.flatMap(r => r.logs).filter(l => l.address === token))
    for (const block of [anchor, at]) {
      for (const account of [first, second]) {
        balances.push({ blockNumber: block.number, blockHash: block.hash, token, account,
          result: await readAt(block, 'balanceOf', account) })
      }
    }
    assert.deepEqual(balances.slice(0, 2).map(x => Number(x.result)), [0, 0])
    return { chainId, anchor, blocks, receipts, transactions, decimals, balances }
  }

  const fork = await rpc('evm_snapshot')
  const before = await payment()
  const paid = before.logs.map(l => decodeEventLog({ abi: circle?.abi ?? local.abi, ...l, strict: true }))
    .filter(e => e.eventName === 'Transfer')
  assert.deepEqual(paid.map(e => [e.args.from.toLowerCase(), e.args.to.toLowerCase(), Number(e.args.value)]),
    [[payer, second, units], [payer, first, units]])
  const pending = await snapshot()
  await mine()
  const original = await snapshot()
  assert.equal(await rpc('evm_revert', fork), true)
  assert.equal(await rpc('eth_getTransactionReceipt', before.transactionHash), null)
  await mine()
  const replacement = await payment()
  assert.equal(before.transactionHash, replacement.transactionHash)
  assert.notEqual(before.blockHash, replacement.blockHash)
  await mine()
  const adopted = await snapshot()
  await transfer(first, payer, cap)
  const refundPending = await snapshot()
  await mine()
  const settled = await snapshot()
  assert.deepEqual(settled.balances.slice(-2).map(x => Number(x.result)), [units - cap, units])

  // A legitimate second token transfer violates the one-payment-per-order policy.
  await transfer(payer, first, units)
  await mine()
  const duplicate = await snapshot()
  assert.deepEqual(duplicate.balances.slice(-2).map(x => Number(x.result)), [2 * units - cap, units])
  return { orders, views: [pending, original, adopted, refundPending, settled], duplicate }
}

try {
  process.stdout.write(JSON.stringify(await record()) + '\n')
} catch (error) {
  console.error(error)
  process.exitCode = 1
} finally {
  await provider.disconnect()
}
