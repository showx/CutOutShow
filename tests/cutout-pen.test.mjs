import assert from 'node:assert/strict'
import test from 'node:test'
import { flattenPenPath } from '../static/cutoutPen.js'

test('corner anchors export exactly as clicked and a closed path has no repeated endpoint', () => {
  const corners = [{x: 0, y: .1}, {x: 1, y: .4}, {x: .2, y: .8}]
  assert.deepEqual(flattenPenPath(corners, 2048, 1024), corners)
  assert.deepEqual(flattenPenPath(corners, 2048, 1024, false), corners)
})

test('symmetric tangent handles trace a cubic at source resolution and keep all anchors under budget', () => {
  const nodes = [{ x: .1, y: .6, handle: { x: .1, y: .2 } }, { x: .9, y: .6, handle: { x: .9, y: 1 } }]
  const open = flattenPenPath(nodes, 2048, 1024, false)
  assert.ok(open.length > 10)
  assert.deepEqual(open[0], { x: .1, y: .6 })
  assert.deepEqual(open.at(-1), { x: .9, y: .6 })
  assert.ok(open.some(p => Math.abs(p.x - .5) < .001 && Math.abs(p.y - .3) < .001))
  const corners = [...nodes, {x: .5, y: .95}]
  const limited = flattenPenPath(corners, 8192, 8192, true, 7)
  assert.equal(limited.length, 7)
  for (const n of corners) assert.ok(limited.some(p => n.x === p.x && n.y === p.y))
  assert.ok(limited.every(p => p.x >= 0 && p.x <= 1 && p.y >= 0 && p.y <= 1))
  assert.deepEqual(flattenPenPath(corners, 8192, 8192, true, 2), [])
})
