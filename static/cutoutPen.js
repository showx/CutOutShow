// Keep the pointer coordinates normalized. Measure approximation error at the
// original image resolution, so preview zoom never changes the exported contour.
const midpoint = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 })

function distanceToChord(point, start, end, width, height) {
  const dx = (end.x - start.x) * width, dy = (end.y - start.y) * height
  const px = (point.x - start.x) * width, py = (point.y - start.y) * height
  const length2 = dx * dx + dy * dy
  const t = length2 ? Math.min(1, Math.max(0, (px * dx + py * dy) / length2)) : 0
  return Math.hypot(px - t * dx, py - t * dy)
}

/** Flatten a cubic pen path, retaining every anchor within the supplied budget. */
export function flattenPenPath(nodes, width, height, closed = true, maxPoints = 512) {
  const limit = Math.max(0, Math.min(512, Math.floor(maxPoints)))
  if (!nodes.length || nodes.length > limit) return []
  const normalized = ({ x, y }) => ({ x: Math.max(0, Math.min(1, x)), y: Math.max(0, Math.min(1, y)) })
  if (nodes.length === 1) return [normalized(nodes[0])]
  const w = Math.max(1, width - 1), h = Math.max(1, height - 1)
  function segment(a, b, c, d) {
    const error = Math.max(distanceToChord(b, a, d, w, h), distanceToChord(c, a, d, w, h))
    return { a, b, c, d, error }
  }
  const curves = []
  const count = closed ? nodes.length : nodes.length - 1
  for (let i = 0; i < count; i++) {
    const start = nodes[i], end = nodes[(i + 1) % nodes.length]
    const incoming = end.handle ? { x: 2 * end.x - end.handle.x, y: 2 * end.y - end.handle.y } : end
    curves.push(segment(start, start.handle ?? start, incoming, end))
  }
  // Subdivide the least accurate piece first. Long smooth segments and hard
  // corners thus leave more of the point budget for highly curved edges.
  const segmentLimit = closed ? limit : limit - 1
  while (curves.length < segmentLimit) {
    let worst = -1, error = 0.35
    for (let i = 0; i < curves.length; i++) {
      if (curves[i].error > error) {
        worst = i
        error = curves[i].error
      }
    }
    if (worst < 0) break
    const { a, b, c, d } = curves[worst]
    const ab = midpoint(a, b), bc = midpoint(b, c), cd = midpoint(c, d)
    const abc = midpoint(ab, bc), bcd = midpoint(bc, cd), middle = midpoint(abc, bcd)
    curves.splice(worst, 1, segment(a, ab, abc, middle), segment(middle, bcd, cd, d))
  }
  const points = curves.map(curve => normalized(curve.a))
  if (!closed) points.push(normalized(nodes[nodes.length - 1]))
  return points
}
