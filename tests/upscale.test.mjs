import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { JSDOM } from 'jsdom'
import { createUpscaleWorkspace } from '../static/upscale.js'

const page = await readFile(new URL('../preview.html', import.meta.url), 'utf8')
const file = name => new File([name], name, {type:'image/png'})
const png = name => new Response(new Blob([name], {type:'image/png'}))

function setup(t, zip, saveHistory) {
  const dom = new JSDOM(page), doc = dom.window.document, el = id => doc.getElementById(id)
  const urls = new Map(), revoked = []
  let serial = 0
  t.mock.method(URL, 'createObjectURL', blob => {
    const url = 'blob:local-' + (++serial)
    urls.set(url, blob)
    return url
  })
  t.mock.method(URL, 'revokeObjectURL', url => { revoked.push(url); urls.delete(url) })
  const oldImage = globalThis.Image
  globalThis.Image = class {
    async decode() {
      const file = urls.get(this.src)
      if (file.name.startsWith('broken')) throw Error('invalid encoding')
      this.naturalWidth = file.name.startsWith('wide') ? 8200 : 100
      this.naturalHeight = 200
    }
  }
  t.after(() => { globalThis.Image = oldImage; dom.window.close() })
  el('controls').disabled = false
  const controller = createUpscaleWorkspace(el, zip, saveHistory)
  const rows = () => [...el('upscaleList').children]
  const states = () => rows().map(row => row.dataset.state)
  const scale = factor => { el('upscaleScale').value = String(factor); el('upscaleScale').onchange() }
  return {el, controller, rows, states, scale, revoked, urls, dom}
}

test('validates every import and recomputes pending output sizes when the scale changes', async t => {
  const {el, controller, states, rows, scale, urls} = setup(t)
  const fetch = t.mock.method(globalThis, 'fetch')
  assert.equal(el('upscaleScale').value, '4')
  assert.equal(el('upscalePreview').hasAttribute('src'), false)
  const done = controller.addFiles([file('样图.png'), file('wide.png'), file('broken.png'), new File(['text'], 'note.txt')])
  assert.deepEqual(states(), ['reading', 'reading', 'reading', 'invalid'])
  await done
  assert.deepEqual(states(), ['pending', 'invalid', 'invalid', 'invalid'])
  assert.match(rows()[0].textContent, /100 × 200 → 400 × 800/)
  assert.equal(el('upscaleRun').disabled, true)
  assert.match(el('upscaleNotice').textContent, /python scripts\/download_upscale_model.py/)
  controller.configure({upscale:true, upscale_max_pixels:1_000_000})
  assert.equal(el('upscaleRun').disabled, false)
  scale(8)
  assert.equal(states()[0], 'limited')
  assert.equal(el('upscaleRun').disabled, true)
  assert.match(rows()[0].textContent, /800 × 1600.*100 万像素/)
  scale(2)
  assert.equal(states()[0], 'pending')
  assert.match(rows()[0].textContent, /100 × 200 → 200 × 400/)
  assert.equal(el('upscaleRun').disabled, false)
  assert.equal(fetch.mock.calls.length, 0)
  el('upscaleClear').click()
  assert.deepEqual(states(), [])
  assert.equal(el('upscalePreview').hasAttribute('src'), false)
  assert.equal(urls.size, 0)
})

test('processes sequentially and keeps pending work after pause and HTTP 429; retry skips successes', async t => {
  const {el, controller, rows, states, scale, urls, revoked} = setup(t)
  controller.configure({upscale:true})
  const samples = ['one.png','two.png','three.png'].map(file)
  await controller.addFiles(samples)
  const pending = []
  t.mock.method(globalThis, 'fetch', (path, options) => new Promise(resolve => pending.push({path, options, resolve})))
  const run = el('upscaleRun').onclick()
  assert.deepEqual(states(), ['running', 'pending', 'pending'])
  assert.equal(pending[0].path, '/upscale/4')
  assert.equal(pending[0].options.headers['Content-Type'], 'application/octet-stream')
  assert.equal(pending[0].options.headers['X-Upscale-Model'], 'quality')
  assert.match(pending[0].options.headers['X-Upscale-Job'], /^[0-9a-f]{32}$/)
  assert.equal(pending[0].options.body, samples[0])
  scale(8)
  el('upscalePause').click()
  pending[0].resolve(png('first result'))
  await run
  assert.deepEqual(states(), ['done', 'pending', 'pending'])
  assert.equal(rows()[0].querySelector('a').download, 'one-4x.png')
  assert.match(el('upscalePreviewCaption').textContent, /4×.*400 × 800/)
  el('upscalePreviewOriginal').click()
  assert.equal(urls.get(el('upscalePreview').src), samples[0])
  const secondRun = el('upscaleRun').onclick()
  pending[1].resolve(new Response('', {status:429}))
  await secondRun
  assert.deepEqual(states(), ['done', 'pending', 'pending'])
  assert.match(el('upscaleNotice').textContent, /队列已暂停/)
  const failures = el('upscaleRun').onclick()
  pending[2].resolve(new Response('失败原因', {status:500}))
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(states(), ['done', 'failed', 'running'])
  assert.equal(pending[3].path, '/upscale/8')
  pending[3].resolve(png('third result'))
  await failures
  const retry = el('upscaleRetry').onclick()
  assert.equal(pending[4].options.body, samples[1])
  pending[4].resolve(png('retried result'))
  await retry
  assert.deepEqual(states(), ['done','done','done'])
  rows()[1].querySelector('.upscale-select').click()
  const output = rows()[1].querySelector('a').href
  assert.equal(el('upscalePreview').src, output)
  assert.match(el('upscalePreviewCaption').textContent, /8×.*800 × 1600/)
  rows()[1].querySelector('.upscale-remove').click()
  assert.ok(revoked.includes(output))
  assert.notEqual(el('upscalePreview').src, output)
  el('upscaleClear').click()
  assert.equal(urls.size, 0)
})

test('packages completed PNG blobs with the shared ZIP helper and keeps queued work independent', async t => {
  let entries
  const {el, controller, rows, dom, scale} = setup(t, async results => {
    entries = results
    return new Blob(['archive'], {type:'application/zip'})
  })
  let downloaded
  t.mock.method(dom.window.HTMLAnchorElement.prototype, 'click', function () { downloaded = this.download })
  controller.configure({upscale:true})
  t.mock.method(globalThis, 'fetch', () => Promise.resolve(png('result')))
  scale(2)
  await controller.addFiles([file('same.jpg'), file('same.png')])
  await el('upscaleRun').onclick()
  assert.equal(rows()[0].querySelector('.upscale-download').download, 'same-2x.png')
  assert.match(el('upscalePreviewCaption').textContent, /2×.*200 × 400/)
  await controller.addFiles([file('another.png')])
  await el('upscaleZip').onclick()
  assert.deepEqual(entries.map(item => item.name), ['same-2x.png', 'same-2x.png'])
  assert.deepEqual(await Promise.all(entries.map(item => item.blob.text())), ['result', 'result'])
  assert.equal(downloaded, '高清放大.zip')
  assert.equal(rows()[2].dataset.state, 'pending')
  el('upscaleClear').click()
})

test('removing files during dimension discovery prevents stale preview and request state', async t => {
  const {el, controller, states, urls} = setup(t)
  controller.configure({upscale:true})
  const reading = controller.addFiles([file('first.png'), file('second.png')])
  el('upscaleClear').click()
  await reading
  assert.deepEqual(states(), [])
  assert.equal(el('upscalePreview').hidden, true)
  assert.equal(el('upscaleRun').disabled, true)
  assert.equal(urls.size, 0)
})

test('writes each successful enlargement once with its actual settings before starting the next image', async t => {
  const history = [], requests = []
  let writing, finishWrite
  const startedWrite = new Promise(resolve => { writing = resolve })
  const waitForWrite = new Promise(resolve => { finishWrite = resolve })
  const {el, controller, scale, states, dom} = setup(t, undefined, async entry => {
    history.push(entry)
    if (history.length === 1) { writing(); await waitForWrite }
    return true
  })
  controller.configure({upscale_models:{fast:true, quality:true}})
  scale(2)
  await controller.addFiles([file('first.png'), file('retry.png')])
  let now = 0
  t.mock.method(dom.window.performance, 'now', () => now)
  t.mock.method(globalThis, 'fetch', (path, options) => {
    requests.push(path)
    now += 2200
    return requests.length === 2 ? new Response('处理失败', {status:500}) : png(options.body.name)
  })
  const run = el('upscaleRun').onclick()
  await startedWrite
  assert.deepEqual(requests, ['/upscale/2'])
  assert.equal(el('upscaleTiming').hidden, true)
  now += 60_000
  finishWrite()
  await run
  assert.deepEqual(states(), ['done', 'failed'])
  assert.deepEqual(history.map(entry => entry.name), ['first.png'])
  scale(8)
  el('upscaleModel').value = 'quality'
  el('upscaleModel').onchange()
  await el('upscaleRetry').onclick()
  await el('upscaleRetry').onclick()
  assert.deepEqual(requests, ['/upscale/2', '/upscale/2', '/upscale/8'])
  const records = await Promise.all(history.map(async ({blob, ...fields}) => ({...fields, png:await blob.text()})))
  assert.deepEqual(records, [
    {kind:'upscale', name:'first.png', model:'fast', scale:2, width:100, height:200, outputWidth:200,
      outputHeight:400, duration:'2.2 秒', downloadName:'first-2x.png', png:'first.png'},
    {kind:'upscale', name:'retry.png', model:'quality', scale:8, width:100, height:200, outputWidth:800,
      outputHeight:1600, duration:'2.2 秒', downloadName:'retry-8x.png', png:'retry.png'},
  ])
})

test('history storage errors leave results downloadable and do not interrupt the queue', async t => {
  let entries
  const {el, controller, rows, states, dom, urls} = setup(t, async files => {
    entries = files
    return new Blob(['archive'])
  }, async entry => {
    if (entry.name === 'quota.png') throw new DOMException('Storage full', 'QuotaExceededError')
    return entry.name !== 'unsaved.png'
  })
  controller.configure({upscale:true})
  t.mock.method(globalThis, 'fetch', (path, {body}) => png(body.name))
  t.mock.method(dom.window.HTMLAnchorElement.prototype, 'click', () => {})
  await controller.addFiles(['quota.png', 'unsaved.png', 'saved.png'].map(file))
  await el('upscaleRun').onclick()
  assert.deepEqual(states(), ['done', 'done', 'done'])
  assert.ok(el('upscaleRetry').hidden)
  assert.ok(rows().slice(0, 2).every(row => row.textContent.includes('未存入历史')))
  assert.doesNotMatch(rows()[2].textContent, /未存入历史/)
  await el('upscaleZip').onclick()
  assert.deepEqual(entries.map(entry => entry.name), ['quota-4x.png', 'unsaved-4x.png', 'saved-4x.png'])
  for (const [i, row] of rows().entries()) {
    const link = row.querySelector('.upscale-download')
    assert.equal(link.hidden, false)
    assert.equal(urls.get(link.href), entries[i].blob)
  }
})

test('selects available models and remembers the model used for each completed image', async t => {
  const {el, controller, rows} = setup(t)
  const model = el('upscaleModel')
  controller.configure({upscale:true})
  assert.equal(model.value, 'quality')
  assert.equal(model.options[0].disabled, true)
  controller.configure({upscale_models:{fast:true, quality:false}})
  assert.equal(model.value, 'fast')
  assert.equal(model.options[1].disabled, true)
  controller.configure({upscale_models:{fast:true, quality:true}})
  assert.equal(model.value, 'fast')
  await controller.addFiles([file('first.png'), file('second.png')])
  const posts = []
  let nextStarted
  const secondPost = new Promise(resolve => { nextStarted = resolve })
  t.mock.method(globalThis, 'fetch', (path, options) => new Promise(resolve => {
    posts.push({options, resolve})
    if (posts.length === 2) nextStarted()
  }))
  const run = el('upscaleRun').onclick()
  model.value = 'quality'
  model.onchange()
  assert.match(rows()[0].textContent, /正在放大 · 轻量快速/)
  posts[0].resolve(png('first'))
  await secondPost
  assert.match(rows()[0].textContent, /已完成 · 轻量快速 4× · 用时/)
  posts[1].resolve(png('second'))
  await run
  assert.deepEqual(posts.map(({options}) => options.headers['X-Upscale-Model']), ['fast', 'quality'])
  assert.notEqual(posts[0].options.headers['X-Upscale-Job'], posts[1].options.headers['X-Upscale-Job'])
  assert.match(rows()[1].textContent, /已完成 · 精细 4× · 用时/)
})

test('elapsed time advances while progress is unavailable, polling never overlaps and late responses are ignored', async t => {
  const {el, controller, rows, dom} = setup(t)
  controller.configure({upscale_models:{fast:true}, upscale_progress:true})
  await controller.addFiles([file('first.png'), file('second.png')])
  let time = 0, active = null
  const posts = [], reads = []
  let nextStarted
  const secondPost = new Promise(resolve => { nextStarted = resolve })
  t.mock.method(dom.window.performance, 'now', () => time)
  t.mock.method(dom.window, 'setInterval', callback => { assert.equal(active, null); active = callback; return 1 })
  t.mock.method(dom.window, 'clearInterval', () => { active = null })
  t.mock.method(globalThis, 'fetch', (path, options) => new Promise(resolve => {
    if (options.method === 'POST') {
      posts.push({path, options, resolve})
      if (posts.length === 2) nextStarted()
    } else reads.push({path, options, resolve})
  }))
  const settle = () => new Promise(resolve => setImmediate(resolve))
  const tick = async seconds => { time = seconds * 1000; active(); await settle() }
  const run = el('upscaleRun').onclick()
  assert.equal(el('upscaleTiming').hidden, false)
  assert.match(el('upscaleRemaining').textContent, /正在估算/)
  await tick(1)
  assert.equal(reads[0].path, '/upscale/progress/' + posts[0].options.headers['X-Upscale-Job'])
  reads[0].resolve(Response.json({stage:'queued', position:2}))
  await settle()
  assert.match(el('upscaleStage').textContent, /队列第 2 位/)
  await tick(2)
  await tick(3)
  assert.equal(reads.length, 2)
  assert.match(el('upscaleElapsed').textContent, /3 秒/)
  reads[1].resolve(Response.json({stage:'inference', completed:1, total:3, elapsed_seconds:3, remaining_seconds:6}))
  await settle()
  assert.match(el('upscaleStage').textContent, /模型推理 · 1\/3 块/)
  assert.match(el('upscaleRemaining').textContent, /6 秒/)
  await tick(4)
  assert.match(el('upscaleRemaining').textContent, /5 秒/)
  time = 4250
  posts[0].resolve(png('first'))
  await secondPost
  assert.match(rows()[0].textContent, /用时 4\.3 秒/)
  assert.ok(reads[2].options.signal.aborted)
  reads[2].resolve(Response.json({stage:'encoding', remaining_seconds:200}))
  await settle()
  assert.match(el('upscaleRemaining').textContent, /正在估算/)
  await tick(6)
  assert.equal(reads[3].path, '/upscale/progress/' + posts[1].options.headers['X-Upscale-Job'])
  posts[1].resolve(png('second'))
  await run
  assert.equal(active, null)
  assert.equal(el('upscaleTiming').hidden, true)
  assert.ok(reads[3].options.signal.aborted)
  reads[3].resolve(new Response('', {status:404}))

  controller.configure({upscale:true})
  await controller.addFiles([file('legacy.png')])
  const legacy = el('upscaleRun').onclick()
  await tick(70)
  assert.match(el('upscaleElapsed').textContent, /1 分 4 秒/)
  assert.equal(reads.length, 4)
  posts[2].resolve(png('legacy'))
  await legacy
  assert.equal(active, null)
})
