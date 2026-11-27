import assert from 'node:assert/strict'
import test from 'node:test'
import { JSDOM } from 'jsdom'
import { createImageViewport } from '../static/imageViewport.js'

function fixture(t, options = {}) {
  const dom = new JSDOM('<div id="stage"><canvas></canvas></div>')
  const win = dom.window
  const stage = win.document.querySelector('div')
  const surface = stage.firstChild
  let w = 400, h = 300
  Object.defineProperties(stage, {
    clientWidth: { get: () => w }, clientHeight: { get: () => h },
  })
  const api = createImageViewport(stage, surface, options)
  t.after(() => { api.destroy(); win.close() })
  function event(type, properties = {}) {
    const e = new win.Event(type, { bubbles: true, cancelable: true })
    Object.assign(e, { button: 0, pointerType: 'mouse', pointerId: 1 }, properties)
    surface.dispatchEvent(e)
    return e
  }
  function pixel(x, y) {
    const [left, top] = surface.style.transform.match(/[-.\d]+(?=px)/g).map(Number)
    return [(x - left) / api.getState().scale, (y - top) / api.getState().scale]
  }
  return { api, event, pixel, stage, surface, win, resize(width, height) {
    w = width; h = height
    win.dispatchEvent(new win.Event('resize'))
  } }
}

function near(actual, expected) { assert.ok(Math.abs(actual - expected) < 1e-7, actual + ' vs ' + expected) }

test('native zoom and fit use original pixels and keep the image point under the wheel fixed', t => {
  const { api, event, pixel, surface } = fixture(t)
  api.setImageSize(1600, 1200)
  assert.equal(api.getState().scale, 0.25)
  const before = pixel(90, 60)
  assert.equal(event('wheel', { clientX: 90, clientY: 60, deltaY: -160, deltaMode: 0 }).defaultPrevented, true)
  assert.ok(api.getState().scale > 0.25)
  pixel(90, 60).forEach((n, i) => near(n, before[i]))
  api.actual()
  assert.equal(surface.style.width, '1600px')
  api.zoomBy(1e3)
  assert.equal(api.getState().canZoomIn, false)
  api.fit()
  assert.deepEqual(api.getView(), { scale: 0.25, fitting: true, centerX: 0.5, centerY: 0.5 })
  api.setImageSize(0, 0)
  assert.equal(event('wheel', { deltaY: 100 }).defaultPrevented, false)
})

test('panning, resizing and silent linking retain the same source coordinates', t => {
  const { api, event, pixel, resize } = fixture(t)
  let changes = 0
  const other = fixture(t, { onChange: () => { changes++ } })
  api.setImageSize(1600, 1200)
  api.actual()
  event('pointerdown', { clientX: 120, clientY: 130 })
  event('pointermove', { clientX: 230, clientY: 180 })
  event('pointerup', { clientX: 230, clientY: 180 })
  assert.deepEqual(pixel(200, 150), [690, 550])
  resize(480, 360)
  assert.deepEqual(pixel(240, 180), [690, 550])
  other.api.setImageSize(1600, 1200)
  const initial = changes
  other.api.setView(api.getView())
  assert.equal(changes, initial)
  assert.deepEqual(other.pixel(200, 150), [690, 550])
  // Dragging beyond each edge leaves the last row/column reachable.
  event('pointerdown', { clientX: 0, clientY: 0 })
  event('pointermove', { clientX: -9000, clientY: -9000 })
  assert.deepEqual(pixel(480, 360), [1600, 1200])
})

test('the first editing touch reaches the drawing canvas, a second takes over for anchored pinch', t => {
  let cancelled = 0, downs = 0
  const { api, event, surface, pixel } = fixture(t, {
    canPan: () => false, onCancelDrawing: () => { cancelled++ },
  })
  surface.addEventListener('pointerdown', () => { downs++ })
  api.setImageSize(1000, 750)
  const touch = (id, x, y) => ({ pointerType: 'touch', pointerId: id, clientX: x, clientY: y })
  const anchor = pixel(150, 120)
  event('pointerdown', touch(7, 100, 120))
  event('pointerdown', touch(8, 200, 120))
  event('pointermove', touch(8, 300, 120))
  assert.equal(cancelled, 1)
  assert.equal(downs, 1)
  near(api.getState().scale, 0.8)
  pixel(200, 120).forEach((n, i) => near(n, anchor[i]))
  event('pointerup', touch(8, 300, 120))
  event('pointerup', touch(7, 100, 120))
  event('pointerdown', touch(9, 112, 135))
  assert.equal(downs, 2)
})

test('space or middle-drag temporarily pans in drawing mode; letting go restores the brush', t => {
  const { api, event, pixel, surface } = fixture(t, { canPan: () => false })
  let brushDowns = 0
  surface.addEventListener('pointerdown', () => { brushDowns++ })
  api.setImageSize(1600, 1200)
  api.actual()
  event('pointerenter')
  event('keydown', { code: 'Space' })
  event('pointerdown', { clientX: 60, clientY: 90 })
  event('pointermove', { clientX: 160, clientY: 90 })
  event('pointerup')
  event('keyup', { code: 'Space' })
  event('pointerdown', { button: 1, clientX: 30, clientY: 30 })
  event('pointermove', { clientX: 40, clientY: 80 })
  event('pointerup')
  assert.equal(brushDowns, 0)
  assert.deepEqual(pixel(200, 150), [690, 550])
  event('pointerdown', { clientX: 60, clientY: 90 })
  assert.equal(brushDowns, 1)
})
