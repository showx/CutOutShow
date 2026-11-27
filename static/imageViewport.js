const MAX_SCALE = 16
const clamp = (value, low, high) => Math.max(low, Math.min(high, value))

// Source pixels are the common coordinate system for zoom, drawing, and linked previews.
export function createImageViewport(stage, surface, options = {}) {
  const win = stage.ownerDocument.defaultView
  const controller = new win.AbortController()
  const { signal } = controller
  const previous = []
  function setStyles(element, styles) {
    for (const [key, value] of Object.entries(styles)) {
      previous.push([element, key, element.style[key]])
      element.style[key] = value
    }
  }
  setStyles(stage, { position: 'relative', overflow: 'hidden', touchAction: 'none', userSelect: 'none' })
  setStyles(surface, {
    position: 'absolute', left: '0', top: '0', width: '0px', height: '0px',
    maxWidth: 'none', maxHeight: 'none', transformOrigin: '0 0', transform: '',
    cursor: '', imageRendering: '',
  })

  let width = 0, height = 0, viewportWidth = 0, viewportHeight = 0
  let scale = 1, fitScale = 1, fitting = true
  let left = 0, top = 0
  let spaceDown = false, hovering = false, controlling = false
  const pointers = new Map()
  const canPan = () => options.canPan?.() ?? true
  const minScale = () => Math.min(0.05, fitScale)
  const hasImage = () => width > 0 && height > 0
  const getState = () => ({
    hasImage: hasImage(), scale, fitScale, fitting,
    canZoomIn: hasImage() && scale < MAX_SCALE - 1e-8,
    canZoomOut: hasImage() && scale > minScale() + 1e-8,
  })
  const getView = () => ({
    fitting, scale,
    centerX: width ? (viewportWidth / 2 - left) / (width * scale) : 0.5,
    centerY: height ? (viewportHeight / 2 - top) / (height * scale) : 0.5,
  })
  function cursor() {
    surface.style.cursor = !hasImage() ? '' : controlling ? 'grabbing' : (spaceDown || canPan()) ? 'grab' : ''
  }
  function paint(notify = true) {
    const w = width * scale, h = height * scale
    // A small image can move within its margins. Zooming in from fit therefore
    // keeps an off-centre detail under the pointer even before the image fills the stage.
    left = clamp(left, Math.min(0, viewportWidth - w), Math.max(0, viewportWidth - w))
    top = clamp(top, Math.min(0, viewportHeight - h), Math.max(0, viewportHeight - h))
    surface.style.width = w + 'px'
    surface.style.height = h + 'px'
    surface.style.transform = `translate(${left}px, ${top}px)`
    surface.style.imageRendering = scale >= 2 ? 'pixelated' : ''
    cursor()
    if (notify) options.onChange?.(getState())
  }
  function setView(view, notify = false) {
    fitting = view.fitting
    scale = fitting ? fitScale : clamp(view.scale, minScale(), MAX_SCALE)
    left = viewportWidth / 2 - (fitting ? 0.5 : view.centerX) * width * scale
    top = viewportHeight / 2 - (fitting ? 0.5 : view.centerY) * height * scale
    paint(notify)
  }
  function resize() {
    const w = stage.clientWidth, h = stage.clientHeight
    if (!w || !h || (w === viewportWidth && h === viewportHeight)) return
    const view = getView()
    viewportWidth = w
    viewportHeight = h
    fitScale = hasImage() ? Math.min(1, w / width, h / height) : 1
    setView(view, true)
  }
  function point(event) {
    const box = stage.getBoundingClientRect()
    return { x: event.clientX - box.left - stage.clientLeft, y: event.clientY - box.top - stage.clientTop }
  }
  function zoomAt(value, from, to = from) {
    if (!hasImage() || !Number.isFinite(value) || value <= 0) return
    const next = clamp(value, minScale(), MAX_SCALE)
    left = to.x - (from.x - left) * next / scale
    top = to.y - (from.y - top) * next / scale
    scale = next
    fitting = false
    paint()
  }
  function setZoom(value) { zoomAt(value, { x: viewportWidth / 2, y: viewportHeight / 2 }) }
  function fit() { setView({ fitting: true }, true) }
  function stop(event) {
    if (event.cancelable) event.preventDefault()
    event.stopImmediatePropagation()
  }
  function forgetPointers() {
    const ids = [...pointers.keys()]
    pointers.clear()
    controlling = false
    for (const id of ids) {
      if (stage.hasPointerCapture?.(id)) stage.releasePointerCapture(id)
    }
    cursor()
  }
  function setImageSize(w, h, { reset = true } = {}) {
    if (!reset && w === width && h === height) return
    const view = getView()
    forgetPointers()
    width = Math.max(0, w)
    height = Math.max(0, h)
    viewportWidth = stage.clientWidth
    viewportHeight = stage.clientHeight
    fitScale = hasImage() && viewportWidth && viewportHeight ? Math.min(1, viewportWidth / width, viewportHeight / height) : 1
    setView(reset || !hasImage() ? { fitting: true } : view, true)
  }

  const capture = { capture: true, signal }
  function down(event) {
    if (!hasImage() || (event.button !== 0 && event.button !== 1)) return
    if (event.target.closest?.('button, input, select, a, textarea')) return
    if (pointers.size && (event.pointerType !== 'touch' || !pointers.values().next().value.touch)) return
    const touch = event.pointerType === 'touch'
    const drawing = !controlling && !canPan() && !spaceDown && event.button !== 1
    if (drawing && !touch) return
    pointers.set(event.pointerId, { ...point(event), touch })
    if (drawing) {
      if (pointers.size < 2) return
      options.onCancelDrawing?.()
    }
    controlling = true
    options.onInteraction?.()
    for (const id of pointers.keys()) stage.setPointerCapture?.(id)
    cursor()
    stop(event)
  }
  function move(event) {
    const old = pointers.get(event.pointerId)
    if (!old) return
    const next = { ...point(event), touch: old.touch }
    const ids = [...pointers.keys()]
    pointers.set(event.pointerId, next)
    if (!controlling) return
    stop(event)
    if (ids.length > 1) {
      if (event.pointerId !== ids[0] && event.pointerId !== ids[1]) return
      const other = pointers.get(event.pointerId === ids[0] ? ids[1] : ids[0])
      const before = Math.hypot(old.x - other.x, old.y - other.y)
      const after = Math.hypot(next.x - other.x, next.y - other.y)
      if (before < 1 || after < 1) return
      zoomAt(scale * after / before,
        { x: (old.x + other.x) / 2, y: (old.y + other.y) / 2 },
        { x: (next.x + other.x) / 2, y: (next.y + other.y) / 2 })
    } else if (next.x !== old.x || next.y !== old.y) {
      left += next.x - old.x
      top += next.y - old.y
      fitting = false
      paint()
    }
  }
  function end(event) {
    if (event.type === 'lostpointercapture' && event.target !== stage) return
    if (!pointers.delete(event.pointerId)) return
    if (controlling) stop(event)
    if (!pointers.size) controlling = false
    cursor()
  }
  stage.addEventListener('pointerdown', down, capture)
  stage.addEventListener('pointermove', move, capture)
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) stage.addEventListener(type, end, capture)
  stage.addEventListener('pointerenter', () => { hovering = true; cursor() }, { signal })
  stage.addEventListener('pointerleave', () => { hovering = false }, { signal })
  stage.addEventListener('dragstart', event => { if (surface.contains(event.target)) event.preventDefault() }, { signal })
  stage.addEventListener('wheel', event => {
    if (!hasImage() || !event.deltaY) return
    event.preventDefault()
    options.onInteraction?.()
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? viewportHeight : 1
    zoomAt(scale * Math.exp(-clamp(event.deltaY * unit, -500, 500) * 0.0025), point(event))
  }, { passive: false, signal })
  stage.addEventListener('dblclick', event => {
    if (!hasImage() || !canPan() || event.button !== 0) return
    stop(event)
    options.onInteraction?.()
    if (scale > fitScale + 1e-6) fit()
    else zoomAt(Math.max(1, fitScale * 2), point(event))
  }, capture)
  win.addEventListener('keydown', event => {
    if (event.code !== 'Space' || !hasImage() || (!hovering && event.target !== stage)) return
    if (event.target.closest?.('input, select, textarea, [contenteditable="true"]')) return
    event.preventDefault()
    spaceDown = true
    cursor()
  }, { signal })
  win.addEventListener('keyup', event => {
    if (event.code === 'Space') { spaceDown = false; cursor() }
  }, { signal })
  win.addEventListener('blur', () => { spaceDown = false; forgetPointers() }, { signal })
  const observer = win.ResizeObserver ? new win.ResizeObserver(resize) : null
  if (observer) observer.observe(stage)
  else win.addEventListener('resize', resize, { signal })
  return {
    setImageSize, fit, actual: () => setZoom(1), setZoom, zoomBy: factor => setZoom(scale * factor),
    getView, setView, getState,
    destroy() {
      controller.abort()
      observer?.disconnect()
      forgetPointers()
      for (const [element, key, value] of previous) element.style[key] = value
    },
  }
}
