import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { JSDOM } from 'jsdom'
import { createSamPanel } from '../static/cutoutSamPanel.js'

const page = await readFile(new URL('../preview.html', import.meta.url), 'utf8')

test('point selection reuses masks, refines a chosen object, applies and undoes on the same image', async t => {
  const dom = new JSDOM(page)
  const doc = dom.window.document
  const el = id => doc.getElementById(id)
  el('controls').disabled = false
  const requests = [], composites = [], displayed = []
  const applied = []
  const source = { naturalWidth: 800, naturalHeight: 600 }
  const state = { source, file: new Blob(), result: null, transparent: false, locked: false }
  const oldDocument = globalThis.document, oldImage = globalThis.Image, oldFetch = globalThis.fetch
  Object.assign(globalThis, {
    document: doc,
    Image: class { async decode() {} },
    fetch: async (path, options) => {
      if (path === '/sam/image') {
        requests.push({ path })
        return { ok: true, json: async () => ({ id: 'uploaded' }) }
      }
      const prompt = JSON.parse(options.body)
      requests.push({ path, ...prompt })
      return { ok: true, blob: async () => new Blob([options.body]) }
    },
  })
  t.after(() => {
    Object.assign(globalThis, { document: oldDocument, Image: oldImage, fetch: oldFetch })
    dom.window.close()
  })
  const panel = createSamPanel({
    state: () => state, display: record => displayed.push(record), commit: record => { state.result = record },
    apply: record => { state.result = record; applied.push(record) },
    compose: async request => { composites.push(request); return request.mask },
  })
  const surface = el('samDraw')
  surface.setPointerCapture = () => {}
  surface.hasPointerCapture = () => false
  surface.getBoundingClientRect = () => ({ left: 30, top: 40, width: 400, height: 300 })
  const tap = (x, y) => {
    const event = { clientX: 30 + x * 400, clientY: 40 + y * 300, button: 0, pointerId: 1 }
    surface.onpointerdown(event)
    surface.onpointerup(event)
  }
  const settled = () => new Promise(resolve => setImmediate(resolve))
  const candidates = el('samCandidates').querySelectorAll('button')
  panel.setMode('manual')
  panel.setMode('sam-point')
  assert.equal(requests.length, 0)
  tap(.25, .5)
  await settled()
  assert.deepEqual(requests, [{ path: '/sam/image' }, {
    path: '/sam/points', id: 'uploaded', points: [{ x: .25, y: .5 }], candidate: 0,
  }])
  assert.equal(composites.at(-1).box, null)
  assert.equal(el('samApply').disabled, false)
  assert.equal(el('samHighlight').hidden, false)
  assert.equal(el('samMarks').childElementCount, 1)
  candidates[2].click()
  await settled()
  assert.equal(requests.at(-1).candidate, 2)
  candidates[0].click()
  await settled()
  assert.equal(requests.length, 3)
  assert.equal(composites.length, 2)
  assert.equal(displayed.at(-1).blob, composites[0].mask)

  tap(.6, .4)
  await settled()
  assert.equal(requests.at(-1).points.length, 2)
  assert.equal(requests.at(-1).candidate, 0)
  el('samBackPoint').click()
  await settled()
  assert.equal(requests.at(-1).points.length, 1)
  el('samAction').value = 'remove'
  el('samAction').onchange()
  await settled()
  assert.equal(composites.at(-1).action, 'remove')
  el('samCompare').click()
  assert.equal(displayed.at(-1), null)
  assert.equal(el('samHighlight').hidden, true)
  el('samCompare').click()
  assert.ok(displayed.at(-1)?.blob)
  assert.equal(applied.length, 0)
  el('samApply').click()
  assert.match(state.result.title, /点选/)
  assert.deepEqual(applied, [state.result])
  assert.equal(el('samMarks').childElementCount, 0)
  panel.setMode('sam')
  assert.equal(el('samPointTools').hidden, true)
  el('samUndo').click()
  await settled()
  assert.equal(state.result, null)
  assert.equal(applied.length, 1)

  panel.setMode('sam-point')
  tap(.4, .4)
  panel.setMode('manual')
  await settled()
  assert.equal(el('samApply').disabled, true)
  assert.equal(el('samMarks').childElementCount, 0)
  assert.equal(state.result, null)
})
