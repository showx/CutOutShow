import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import test from 'node:test'
import {JSDOM} from 'jsdom'
import {createCutoutHistory, createHistoryView} from '../static/history.js'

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
    return Response.json({items:[{id:12, name}], page:1, pageSize:20, total:1})
  })
  await client.save({name, mode:'手动', blob:new Blob([png], {type:'image/png'})})
  assert.deepEqual((await client.list()).items, [{id:12, name}])
  assert.deepEqual(new Uint8Array(await (await client.getBlob(12)).arrayBuffer()), png)
  await client.remove(12)
  assert.deepEqual(paths, [['POST','/history'], ['GET','/history?page=1&kind=all'], ['GET','/history/12/image'], ['DELETE','/history/12']])
})

test('history requires a signed-in account before sending a request', t => {
  const request = t.mock.method(globalThis, 'fetch')
  for (const user of [null, undefined, {id:0}]) {
    assert.throws(() => createCutoutHistory(user), /登录/)
  }
  assert.equal(request.mock.callCount(), 0)
})

test('stamp history uses the archived format and shows owners to the administrator', async t => {
  const page = await readFile(new URL('../preview.html', import.meta.url), 'utf8')
  const dom = new JSDOM(page)
  const el = id => dom.window.document.getElementById(id)
  const user = {id:1, role:'admin'}
  const client = createCutoutHistory(user)
  const view = createHistoryView(el, client, user)
  t.after(() => {
    view.close()
    dom.window.close()
  })
  const png = {id:4, kind:'cutout', ownerId:1, mode:'自动', name:'底图.png', createdAt:0}
  const stamp = {kind:'stamp', name:'授权书.docx', company:'甲公司', mode:'自动定位', stampCount:1, createdAt:0}
  const entries = [
    png,
    {...stamp, id:5, ownerId:2, ownerName:'经办人', format:'jpg', downloadName:'授权书-已盖章.zip'},
    {...stamp, id:6, ownerId:1, ownerName:'管理员', format:'png', downloadName:'授权书-已盖章.png'},
  ]
  const urls = []
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(options.headers['X-Account-Id'], '1')
    urls.push(path)
    if (path === '/history?page=1&kind=stamp') {
      return Response.json({items:entries.filter(row => row.kind === 'stamp'), page:1, pageSize:20, total:2})
    }
    return new Response('result', {headers:{'Content-Type':path === '/history/5/file' ? 'application/zip' : 'image/png'}})
  })
  const image = el('historyImage')
  image.decode = t.mock.fn(async () => {})
  el('historyFilter').value = 'stamp'
  await view.load()
  assert.deepEqual(urls, ['/history?page=1&kind=stamp', '/history/5/file'])
  assert.equal(el('historyList').childElementCount, 2)
  assert.match(el('historyList').textContent, /经办人.*自动盖章/)
  assert.match(el('historyInfo').textContent, /甲公司.*自动定位.*1 枚/)
  assert.equal(el('historyDelete').hidden, true)
  assert.equal(el('historyDownload').download, '授权书-已盖章.zip')
  assert.equal(el('historyDownload').textContent, '下载 ZIP')
  assert.equal(el('historyExportOptions').hidden, true)
  assert.equal(el('historyDownload').onclick, null)
  assert.equal(image.decode.mock.callCount(), 0)
  assert.equal(image.hidden, true)
  await el('historyList').lastElementChild.querySelector('button').onclick()
  assert.equal(urls.at(-1), '/history/6/file')
  assert.equal(el('historyDownload').textContent, '下载 PNG')
  assert.equal(el('historyDelete').hidden, false)
  assert.equal(image.hidden, false)
})

test('history colors are opt-in for each cutout, including legacy records', async t => {
  const page = await readFile(new URL('../preview.html', import.meta.url), 'utf8')
  const dom = new JSDOM(page)
  const el = id => dom.window.document.getElementById(id)
  const png = new Blob(['original'], {type:'image/png'})
  const rows = [
    {id:1, name:'旧图.png', mode:'手动'},
    {id:2, name:'批量图.png', kind:'cutout', mode:'自动', batch:true},
    {id:3, name:'放大图.png', kind:'upscale', scale:2, model:'fast'},
  ].map(entry => ({...entry, createdAt:0, ownerId:1}))
  const client = {list:async () => ({items:rows, total:rows.length, page:1, pageSize:20}), getBlob:async () => png}
  const view = createHistoryView(el, client, {id:1})
  t.after(() => { view.close(); dom.window.close() })
  el('historyImage').decode = async () => {}
  const options = el('historyExportOptions'), mode = el('historyExportBackground')
  const link = el('historyDownload')

  await view.load()
  assert.equal(options.hidden, false)
  assert.equal(mode.value, 'transparent')
  const preventDefault = t.mock.fn()
  await link.onclick({preventDefault})
  assert.equal(preventDefault.mock.callCount(), 0)
  assert.equal(link.href, el('historyImage').src)

  mode.value = 'color'
  await view.load(1)
  assert.equal(mode.value, 'color')
  // A failed conversion must leave the archived download and preview available.
  const preview = link.getAttribute('href')
  await link.onclick({preventDefault})
  assert.equal(preventDefault.mock.callCount(), 1)
  assert.match(el('historyPreviewStatus').textContent, /请重试/)
  assert.equal(link.getAttribute('href'), preview)
  assert.equal(el('historyImage').src, preview)

  await el('historyList').children[1].querySelector('button').onclick()
  assert.equal(options.hidden, false)
  assert.equal(mode.value, 'transparent')
  await el('historyList').children[2].querySelector('button').onclick()
  assert.equal(options.hidden, true)
  assert.equal(link.onclick, null)
})

test('history navigates server pages and follows the last remaining page after a deletion', async t => {
  const dom = new JSDOM(await readFile(new URL('../preview.html', import.meta.url), 'utf8'))
  const el = id => dom.window.document.getElementById(id)
  const rows = Array.from({length:21}, (_, index) => ({
    id:index + 1, ownerId:1, name:'图' + (index + 1), createdAt:0, mode:'自动',
  }))
  const calls = []
  const client = {
    async list(requestedPage, filter) {
      calls.push([requestedPage, filter])
      const page = Math.min(requestedPage, Math.ceil(rows.length / 20))
      return {items:rows.slice((page - 1) * 20, page * 20), page, pageSize:20, total:rows.length}
    },
    async getBlob() { return new Blob(['png'], {type:'image/png'}) },
    async remove(id) {
      assert.equal(id, 21)
      rows.pop()
    },
  }
  el('historyWorkspace').hidden = false
  el('historyImage').decode = async () => {}
  const view = createHistoryView(el, client, {id:1})
  t.after(() => { view.close(); dom.window.close() })
  await view.load()
  assert.equal(el('historyList').childElementCount, 20)
  assert.equal(el('historyPager').hidden, false)
  assert.equal(el('historyPrevious').disabled, true)
  assert.equal(el('historyNext').disabled, false)
  await el('historyNext').onclick()
  assert.equal(el('historyList').childElementCount, 1)
  assert.equal(el('historyName').textContent, '图21')
  assert.match(el('historyStatus').textContent, /共 21 条记录.*2 \/ 2 页/)
  assert.equal(el('historyPrevious').disabled, false)
  assert.equal(el('historyNext').disabled, true)
  await el('historyPrevious').onclick()
  await el('historyNext').onclick()
  const previousConfirm = Object.getOwnPropertyDescriptor(globalThis, 'confirm')
  globalThis.confirm = () => true
  t.after(() => {
    if (previousConfirm) Object.defineProperty(globalThis, 'confirm', previousConfirm)
    else delete globalThis.confirm
  })
  await el('historyDelete').onclick()
  assert.deepEqual(calls, [[1,'all'], [2,'all'], [1,'all'], [2,'all'], [2,'all']])
  assert.equal(el('historyPager').hidden, true)
  assert.equal(el('historyList').childElementCount, 20)
  assert.equal(el('historyName').textContent, '图1')
})

test('changing the history filter resets the page and ignores a pending page response', async t => {
  const dom = new JSDOM(await readFile(new URL('../preview.html', import.meta.url), 'utf8'))
  const el = id => dom.window.document.getElementById(id)
  const entry = {id:1, ownerId:1, name:'图1', mode:'自动', createdAt:0}
  const calls = []
  let finishPage
  const client = {
    async list(page, filter) {
      calls.push([page, filter])
      if (page === 2) return new Promise(resolve => { finishPage = resolve })
      const items = filter === 'all' ? [entry] : []
      return {page, pageSize:20, items, total:items.length ? 21 : 0}
    },
    async getBlob() { return new Blob(['png'], {type:'image/png'}) },
  }
  el('historyImage').decode = async () => {}
  const view = createHistoryView(el, client, {id:1})
  t.after(() => { view.close(); dom.window.close() })
  await view.load()
  const pending = el('historyNext').onclick()
  el('historyFilter').value = 'upscale'
  await view.load()
  finishPage({page:2, pageSize:20, items:[entry], total:21})
  await pending
  assert.deepEqual(calls, [[1,'all'], [2,'all'], [1,'upscale']])
  assert.match(el('historyStatus').textContent, /还没有高清放大记录/)
  assert.equal(el('historyContent').hidden, true)
  assert.equal(el('historyPager').hidden, true)
  assert.equal(el('historyList').childElementCount, 0)
})
