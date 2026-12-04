import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { JSDOM } from 'jsdom'
import { workspaceFetch } from '../static/workspaceFetch.js'

const page = await readFile(new URL('../preview.html', import.meta.url), 'utf8')

function setup(t, saveHistory, exportOptions, buildBatchZip) {
  const dom = new JSDOM(page)
  const oldDocument = globalThis.document
  const doc = globalThis.document = dom.window.document
  const el = id => doc.getElementById(id)
  el('controls').disabled = false
  el('batchWorkspace').hidden = false
  const createBatchCutout = new Function('buildBatchZip', el('batchQueueTools').textContent + '\nreturn createBatchCutout')(buildBatchZip)
  t.after(() => {
    el('batchClear').click()
    globalThis.document = oldDocument
    dom.window.close()
  })
  const queue = createBatchCutout(el, saveHistory, workspaceFetch, exportOptions)
  const type = value => el('batchWorkspace').querySelector('input[name="batchType"][value="' + value + '"]')
  return { queue, type, el }
}

const file = name => new File([name], name, { type: 'image/png' })
const ok = () => new Response(new Blob(['png'], { type: 'image/png' }))

test('batch queue retains pending files across a pause and HTTP 429, and retries only failed files using the selected type', async t => {
  const history = []
  const { queue, type, el } = setup(t, async ({ name, blob, mode, batch }) => {
    history.push({ name, result: await blob.text(), mode, batch })
    return true
  })
  let finishFirst
  const first = new Promise(resolve => { finishFirst = resolve })
  const requested = []
  const paths = []
  const responses = [first, new Response('', { status: 429 }), ok(), new Response('无法处理', { status: 500 }), ok()]
  t.mock.method(globalThis, 'fetch', (path, options) => {
    paths.push(path)
    requested.push(options.body.text().then(body => body.split('\n').at(-1)))
    return responses.shift()
  })
  queue.add(['one.png', 'two.png', 'three.png'].map(file))
  for (const value of ['auto', 'portrait', 'modnet', 'glow', 'emission']) {
    assert.equal(type(value).type, 'radio')
    assert.equal(type(value).checked, false)
  }
  assert.equal(el('batchRun').disabled, true)
  el('batchRun').click()
  assert.equal(requested.length, 0)
  type('auto').click()
  assert.equal(el('batchRun').disabled, false)
  const states = () => Array.from(el('batchList').children, row => row.dataset.state)

  const processing = el('batchRun').onclick()
  assert.deepEqual(states(), ['running', 'pending', 'pending'])
  el('batchStop').click()
  finishFirst(ok())
  await processing
  assert.deepEqual(states(), ['done', 'pending', 'pending'])
  assert.equal(el('batchRun').disabled, false)
  assert.deepEqual(await Promise.all(requested), ['one.png'])

  await el('batchRun').onclick()
  assert.deepEqual(states(), ['done', 'pending', 'pending'])
  assert.equal(el('batchRun').disabled, false)
  assert.deepEqual(await Promise.all(requested), ['one.png', 'two.png'])
  assert.deepEqual(history.map(record => record.name), ['one.png'])

  await el('batchRun').onclick()
  assert.deepEqual(states(), ['done', 'done', 'failed'])
  assert.deepEqual(history.map(record => record.name), ['one.png', 'two.png'])
  assert.equal(el('batchRetry').hidden, false)
  type('modnet').click()
  await el('batchRetry').onclick()
  assert.deepEqual(states(), ['done', 'done', 'done'])
  assert.deepEqual(await Promise.all(requested), ['one.png', 'two.png', 'two.png', 'three.png', 'three.png'])
  assert.deepEqual(paths, ['/batch/cutout/auto', '/batch/cutout/auto', '/batch/cutout/auto', '/batch/cutout/auto', '/batch/cutout/modnet'])
  const autoLabel = type('auto').labels[0].querySelector('strong').textContent
  assert.deepEqual(history, [
    { name: 'one.png', result: 'png', mode: autoLabel, batch: true },
    { name: 'two.png', result: 'png', mode: autoLabel, batch: true },
    { name: 'three.png', result: 'png', mode: '快速人像', batch: true },
  ])
})

test('choosing MODNet before adding files enables processing only after import and explicit start', async t => {
  const { queue, type, el } = setup(t)
  const paths = []
  t.mock.method(globalThis, 'fetch', async path => {
    paths.push(path)
    return ok()
  })

  type('modnet').click()
  assert.equal(el('batchRun').disabled, true)
  queue.add([file('portrait.png')])
  assert.equal(el('batchRun').disabled, false)
  assert.deepEqual(paths, [])
  await el('batchRun').onclick()
  assert.deepEqual(paths, ['/batch/cutout/modnet'])
  assert.equal(el('batchList').firstElementChild.dataset.state, 'done')
})

test('batch results remain downloadable when the browser cannot save history', async t => {
  const { queue, type, el } = setup(t, async () => false)
  t.mock.method(globalThis, 'fetch', ok)
  type('emission').click()
  queue.add([file('glow.png')])
  await el('batchRun').onclick()
  const row = el('batchList').firstElementChild
  assert.equal(row.dataset.state, 'done')
  assert.equal(row.querySelector('a').hidden, false)
  assert.equal(el('batchDownload').disabled, false)
})

test('batch PNG and ZIP use the selected export color and keep the original cutouts for later downloads', async t => {
  let color = null
  const originals = []
  const archives = []
  const singles = []
  const colors = []
  const { queue, type, el } = setup(t, ({ blob }) => originals.push(blob), {
    getColor: () => color,
    resetColor: () => { color = null },
    downloadCutout: (link, blob, selected) => singles.push([link.download, blob, selected]),
    exportCutoutBlob: async (blob, selected) => {
      colors.push(selected)
      color = '#abcdef'
      return new Blob([blob, selected])
    },
  }, entries => {
    archives.push(entries)
    return new Blob()
  })
  t.mock.method(globalThis, 'fetch', ok)
  t.mock.method(document.defaultView.HTMLAnchorElement.prototype, 'click', () => {})
  t.mock.timers.enable({ apis: ['setTimeout'] })
  queue.add([file('a.png'), file('b.png')])
  type('auto').click()
  await el('batchRun').onclick()
  const link = el('batchList').querySelector('a')
  const click = () => new Event('click', { cancelable: true })
  const transparentClick = click()
  await link.onclick(transparentClick)
  assert.equal(transparentClick.defaultPrevented, false)
  await el('batchDownload').onclick()
  assert.deepEqual(archives[0].map(entry => entry.blob), originals)
  assert.deepEqual(colors, [])

  color = '#123456'
  const coloredClick = click()
  await link.onclick(coloredClick)
  assert.equal(coloredClick.defaultPrevented, true)
  assert.deepEqual(singles, [['a-抠图.png', originals[0], '#123456']])
  await el('batchDownload').onclick()
  assert.deepEqual(colors, ['#123456', '#123456'])
  assert.deepEqual(await Promise.all(archives[1].map(entry => entry.blob.text())), ['png#123456', 'png#123456'])
  assert.deepEqual(archives[1].map(entry => entry.name), ['a-抠图.png', 'b-抠图.png'])

  color = null
  await el('batchDownload').onclick()
  archives[2].forEach((entry, index) => assert.equal(entry.blob, originals[index]))
  color = '#ff0000'
  el('batchClear').click()
  assert.equal(color, null)
  t.mock.timers.tick(60000)
})
