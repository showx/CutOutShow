import assert from 'node:assert/strict'
import test from 'node:test'
import { renderCutoutInspection } from '../static/cutoutInspection.js'

const green = [5, 196, 0, 255]
const red = [255, 0, 0, 255]

function fixture(width, height) {
  const source = { naturalWidth: width, naturalHeight: height, pixels: new Uint8ClampedArray(width * height * 4) }
  const result = new Uint8ClampedArray(source.pixels.length)
  const rowBytes = width * 4
  const scratch = {
    clearRect() {},
    drawImage(image, _x, y) { this.image = image; this.y = y },
    getImageData(_x, _y, w, h) {
      return { width: w, height: h, data: this.image.pixels.slice(this.y * rowBytes, (this.y + h) * rowBytes) }
    },
  }
  const canvas = {
    ownerDocument: { createElement: () => ({ getContext: () => scratch }) },
    getContext: () => ({
      putImageData(image, _dx, destY, _x, firstRow, _w, rows) {
        result.set(image.data.subarray(firstRow * rowBytes, (firstRow + rows) * rowBytes), (destY + firstRow) * rowBytes)
      },
    }),
  }
  return {
    source, canvas, scratch,
    set: (x, y, rgba) => source.pixels.set(rgba, (y * width + x) * 4),
    get: (x, y) => [...result.slice((y * width + x) * 4, (y * width + x + 1) * 4)],
  }
}

test('draws red one source pixel outside an opaque shape and its holes, keeping original colors', async () => {
  const f = fixture(9, 9)
  const shirt = [192, 31, 20, 255]
  for (let y = 2; y <= 6; y++) for (let x = 2; x <= 6; x++) f.set(x, y, shirt)
  f.set(4, 4, [124, 81, 63, 0])
  const original = f.source.pixels.slice()
  const info = await renderCutoutInspection(f.source, f.canvas)
  assert.equal(info.hasTransparency, true)
  assert.ok(info.markedPixels > 0)
  assert.deepEqual([f.canvas.width, f.canvas.height], [9, 9])
  assert.deepEqual(f.get(1, 3), red)
  assert.deepEqual(f.get(4, 4), red)
  assert.deepEqual(f.get(2, 3), shirt)
  assert.deepEqual(f.get(0, 3), green)
  assert.deepEqual(f.get(7, 3), red)
  assert.deepEqual(f.get(8, 3), green)
  assert.ok(f.get(1, 1)[0] > 5 && f.get(1, 1)[0] < 255)
  assert.deepEqual(f.source.pixels, original)
})

test('honors faint isolated remnants and preserves uniformly translucent material', async () => {
  const f = fixture(12, 8)
  f.set(1, 1, [40, 80, 120, 2])
  const translucent = [35, 65, 120, 128]
  for (let y = 2; y <= 6; y++) for (let x = 6; x <= 10; x++) f.set(x, y, translucent)
  await renderCutoutInspection(f.source, f.canvas)
  assert.deepEqual(f.get(1, 2), [7, 194, 0, 255])
  assert.deepEqual(f.get(1, 3), green)
  assert.deepEqual(f.get(8, 4), [20, 130, 60, 255])
  assert.deepEqual(f.get(5, 4), [130, 98, 0, 255])
})

test('black and white Alpha shows the actual coverage of every source pixel', async () => {
  const f = fixture(4, 1)
  const levels = [0, 2, 128, 255]
  levels.forEach((alpha, x) => f.set(x, 0, [235, 23, 127, alpha]))
  const original = f.source.pixels.slice()
  assert.deepEqual(await renderCutoutInspection(f.source, f.canvas, { alphaOnly: true }), { hasTransparency: true, markedPixels: 0 })
  levels.forEach((alpha, x) => assert.deepEqual(f.get(x, 0), [alpha, alpha, alpha, 255]))
  assert.deepEqual(f.source.pixels, original)
})

test('matches the one-pixel outline across strip boundaries and does not wrap left/right', async () => {
  const width = 1024, split = 256
  const f = fixture(width, split + 4)
  f.set(width - 1, split - 1, [0, 0, 0, 255])
  f.set(50, split, [0, 0, 0, 255])
  await renderCutoutInspection(f.source, f.canvas)
  assert.deepEqual(f.get(50, split - 1), red)
  assert.deepEqual(f.get(50, split - 2), green)
  assert.deepEqual(f.get(width - 1, split), red)
  assert.deepEqual(f.get(width - 1, split + 1), green)
  assert.deepEqual(f.get(0, split), green)
})

test('reports transparency without adding a border to a flattened image or to an empty canvas', async () => {
  const f = fixture(1, 1)
  assert.deepEqual(await renderCutoutInspection(f.source, f.canvas), { hasTransparency: true, markedPixels: 0 })
  assert.deepEqual(f.get(0, 0), green)
  f.set(0, 0, [6, 7, 8, 255])
  assert.deepEqual(await renderCutoutInspection(f.source, f.canvas), { hasTransparency: false, markedPixels: 0 })
  assert.deepEqual(f.get(0, 0), [6, 7, 8, 255])
})

test('supports cancellation and gives a readable error when browser pixel access is blocked', async () => {
  const f = fixture(2, 2)
  await assert.rejects(renderCutoutInspection(f.source, f.canvas, { signal: AbortSignal.abort() }), { name: 'AbortError' })
  f.scratch.getImageData = () => { throw new DOMException('blocked', 'SecurityError') }
  await assert.rejects(renderCutoutInspection(f.source, f.canvas), /从本机导入/)
})
