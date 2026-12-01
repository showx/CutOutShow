import assert from 'node:assert/strict'
import test from 'node:test'
import {createCutoutHistory} from '../static/history.js'

test('a signed-in account can save, list, download and delete its history', async t => {
  const client = createCutoutHistory({id:17})
  const png = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10, 0, 255])
  const name = '产品.白底.png'
  const paths = []
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(options.headers['X-Account-Id'], '17')
    const method = options.method || 'GET'
    paths.push([method, path])
    if (method === 'POST') {
      const bytes = new Uint8Array(await options.body.arrayBuffer())
      const end = bytes.indexOf(10)
      const metadata = JSON.parse(new TextDecoder().decode(bytes.subarray(0, end)))
      assert.equal(metadata.name, name)
      assert.equal(metadata.mode, '手动')
      assert.deepEqual(bytes.slice(end + 1), png)
      return Response.json({id:12})
    }
    if (method === 'DELETE') return new Response(null, {status:204})
    if (path.endsWith('/image')) return new Response(png, {headers:{'Content-Type':'image/png'}})
    return Response.json([{id:12, name}])
  })
  await client.save({name, mode:'手动', blob:new Blob([png], {type:'image/png'})})
  assert.deepEqual(await client.list(), [{id:12, name}])
  assert.deepEqual(new Uint8Array(await (await client.getBlob(12)).arrayBuffer()), png)
  await client.remove(12)
  assert.deepEqual(paths, [['POST','/history'], ['GET','/history'], ['GET','/history/12/image'], ['DELETE','/history/12']])
})

test('history requires a signed-in account before sending a request', t => {
  const request = t.mock.method(globalThis, 'fetch')
  for (const user of [null, undefined, {id:0}]) {
    assert.throws(() => createCutoutHistory(user), /登录/)
  }
  assert.equal(request.mock.callCount(), 0)
})
