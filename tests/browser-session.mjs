// Run with node tests/browser-session.mjs. No network or real credentials.
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'

const source = readFileSync(new URL('../web/bridge.js', import.meta.url), 'utf8')
const storage = new Map()
async function visit(token, status, expected) {
  const memory = new WebAssembly.Memory({initial: 10})
  const queue = [{id: 1, method: 'GET', path: 'status', token}]
  const callbacks = {}
  const api = {
    memory, blood_alloc: () => 0, blood_free() {}, dashboard_boot() {},
    dashboard_take() {
      const bytes = new TextEncoder().encode(JSON.stringify(queue.shift()))
      new Uint8Array(memory.buffer).set(bytes)
      return bytes.length
    },
    dashboard_load() {}
  }
  const host = {
    TextEncoder, TextDecoder, location: {search: ''}, setMeasureScale() {},
    setInterval(fn, ms) { callbacks[ms] = fn },
    localStorage: {
      getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v),
      removeItem: k => storage.delete(k)
    },
    async fetch(path, options) {
      host.request = {path, options}
      return {status, ok: status === 200, headers: {get: () => 'session'}, text: async () => '{}'}
    }
  }
  runInNewContext(source.slice(source.indexOf('const LABEL_SCALE')).replaceAll('export ', ''), host)
  host.connect(api, 1, () => {})
  await callbacks[100]()
  assert.equal(host.request.path, '/api/status')
  assert.equal(host.request.options.mode, 'same-origin')
  assert.equal(host.request.options.credentials, 'omit')
  assert.equal(host.request.options.headers.Authorization, 'Bearer ' + expected)
}
await visit('master', 200, 'master')
assert.deepEqual([...storage.values()], ['session'])
await visit('', 200, 'session')
await visit('', 403, 'session')
assert.equal(storage.size, 0)
