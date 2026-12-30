// Optional local Circle v2.2.0 implementation and proxy. The Python caller
// reads the pinned archive in memory and supplies unmodified Solidity sources.
import { strict as assert } from 'node:assert'
import { readFileSync } from 'node:fs'
import { text } from 'node:stream/consumers'
import compiler from 'solc-0612'
import linker from 'solc-0612/linker.js'
import { encodeDeployData, encodeFunctionData } from 'viem'

const oz = new URL('../node_modules/openzeppelin-3/', import.meta.url)
assert.equal(JSON.parse(readFileSync(new URL('package.json', oz))).version, '3.4.2')
assert.match(compiler.version(), /^0\.6\.12\+/)
const contracts = JSON.parse(await text(process.stdin))
const implPath = 'contracts/v2/FiatTokenV2_2.sol'
const proxyPath = 'contracts/v1/FiatTokenProxy.sol'
const output = JSON.parse(compiler.compile(JSON.stringify({
  language: 'Solidity',
  sources: {
    [implPath]: { content: contracts[implPath] },
    [proxyPath]: { content: contracts[proxyPath] },
  },
  settings: {
    optimizer: { enabled: true, runs: 10000000 },
    outputSelection: { '*': { '*': ['abi', 'evm.bytecode.object', 'evm.deployedBytecode.object'] } },
  },
}), {
  import(path) {
    if (Object.hasOwn(contracts, path)) return { contents: contracts[path] }
    const external = /^@openzeppelin\/contracts\/([A-Za-z0-9_/-]+\.sol)$/.exec(path)
    assert(external, 'unexpected Solidity import: ' + path)
    return { contents: readFileSync(new URL(external[1], oz), 'utf8') }
  },
}))
for (const e of output.errors ?? [])
  if (e.severity === 'error') throw Error(e.formattedMessage)
const impl = output.contracts[implPath].FiatTokenV2_2
const proxy = output.contracts[proxyPath].FiatTokenProxy
export const abi = impl.abi

export async function deploy(send, rpc, payer, admin) {
  const source = 'contracts/util/SignatureChecker.sol'
  const library = output.contracts[source].SignatureChecker
  const { contractAddress: checker } = await send({
    from: payer, data: '0x' + library.evm.bytecode.object, gas: '0x700000',
  })
  // Solidity substitutes this library's own address into the first PUSH20.
  const runtime = library.evm.deployedBytecode.object
  assert.equal(runtime.slice(0, 42), '73' + '0'.repeat(40))
  assert.equal(await rpc('eth_getCode', checker, 'latest'),
    '0x73' + checker.slice(2) + runtime.slice(42))
  const linked = code => '0x' + linker.linkBytecode(code, { [source]: { SignatureChecker: checker } })
  async function create(contract, from, args) {
    const bytecode = linked(contract.evm.bytecode.object)
    const data = encodeDeployData({ abi: contract.abi, bytecode, args })
    const { contractAddress: to } = await send({ from, data, gas: '0x700000' })
    assert.equal(await rpc('eth_getCode', to, 'latest'), linked(contract.evm.deployedBytecode.object))
    return to
  }
  function write(to, functionName, ...args) {
    const data = encodeFunctionData({ abi, functionName, args })
    return send({ from: payer, to, data })
  }
  async function init(to, name, ticker) {
    await write(to, 'initialize', name, ticker, 'TEST', 6, payer, payer, payer, payer)
    await write(to, 'initializeV2', name)
    await write(to, 'initializeV2_1', payer)
    await write(to, 'initializeV2_2', [], ticker)
  }
  const implementation = await create(impl, payer, [])
  await init(implementation, 'Implementation Fixture', 'IMPL')
  const token = await create(proxy, admin, [implementation])
  const data = encodeFunctionData({ abi: proxy.abi, functionName: 'implementation' })
  const target = await rpc('eth_call', { from: admin, to: token, data }, 'latest')
  assert.equal(BigInt(target), BigInt(implementation))
  await init(token, 'Checkout Fixture', 'LOCAL')
  const supply = 10000000n
  await write(token, 'configureMinter', payer, supply)
  const anchor = await write(token, 'mint', payer, supply)
  return { token, anchor }
}
