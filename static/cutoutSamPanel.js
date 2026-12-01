import {workspaceFetch} from './workspaceFetch.js'

const maxCachedPreviewBytes = 32 * 1024 * 1024

async function openPng(blob) {
  const url = URL.createObjectURL(blob)
  const image = new Image()
  image.src = url
  try {
    await image.decode()
    return {image, url, blob}
  } catch (error) {
    URL.revokeObjectURL(url)
    throw error
  }
}

// The image of an applied edit belongs to the page. Undo keeps compressed PNGs
// only, so keeping a few earlier boxes does not keep their full canvases alive.
export function createSamPanel({state, display, commit, apply = commit, compose, onChange}) {
  const el = id => document.getElementById(id)
  const surface = el('samDraw'), rect = el('samRect')
  const candidateButtons = Array.from(el('samCandidates').querySelectorAll('button'))
  let mode = null, busy = false, comparing = false
  let firstVisit = true
  let imageId = null, pending = null, drag = null, candidate = null, selection = null
  let highlightUrl = null
  const history = []
  const message = value => { el('samStatus').textContent = value }
  const selectionName = () => mode === 'sam-point' ? '点选' : '框选'

  function sync() {
    const {source, locked, transparent, result} = state()
    const ready = !!source && !locked && (transparent !== null || !!result)
    el('samPanel').hidden = !mode
    surface.hidden = !mode || !ready
    el('samAction').disabled = busy || !ready
    if (mode && firstVisit && ready) {
      el('samAction').value = result ? 'keep' : 'isolate'
      if (!result && transparent) message('已导入透明图片。可以提取对象或移除残留，补回已删的部分需要原图。')
      firstVisit = false
    }
    const points = selection?.points || []
    el('samPointTools').hidden = mode !== 'sam-point'
    el('samHighlight').hidden = !highlightUrl || busy || comparing
    el('samBackPoint').disabled = busy || !points.length
    el('samPointCount').textContent = points.length ? '已点 ' + points.length + ' / 6' : ''
    candidateButtons.forEach((button, index) => {
      button.disabled = busy || !points.length
      button.setAttribute('aria-pressed', String(!!points.length && selection.index === index))
    })
    el('samApply').disabled = busy || !candidate || !ready
    el('samApply').textContent = '应用' + selectionName()
    el('samCancel').disabled = !busy && !selection && !candidate
    el('samCancel').textContent = mode === 'sam-point' ? '清空点选' : '取消框选'
    el('samCompare').disabled = !candidate || busy
    el('samCompare').textContent = '看' + selectionName() + (comparing ? '后' : '前')
    el('samCompare').setAttribute('aria-pressed', String(comparing))
    el('samUndo').disabled = busy || !history.length
    el('samUndo').textContent = '撤销上次应用'
    if (mode) {
      el('save').hidden = !result || !!candidate || busy
      el('autoReport').hidden = !result?.report || (!!candidate && !comparing)
    }
    onChange?.()
  }

  function drawBox(box) {
    rect.hidden = !box
    if (!box) return
    Object.assign(rect.style, {left:box.x*100+'%', top:box.y*100+'%',
      width:box.width*100+'%', height:box.height*100+'%'})
  }

  function drawSelection() {
    drawBox(selection?.box)
    const marks = (selection?.points || []).map((p, i) => {
      const marker = document.createElement('span')
      marker.style.left = p.x * 100 + '%'
      marker.style.top = p.y * 100 + '%'
      marker.textContent = String(i + 1)
      return marker
    })
    el('samMarks').replaceChildren(...marks)
  }

  function highlight(mask) {
    if (highlightUrl) URL.revokeObjectURL(highlightUrl)
    highlightUrl = mask ? URL.createObjectURL(mask) : null
    el('samHighlight').style.maskImage = highlightUrl ? 'url("' + highlightUrl + '")' : ''
  }

  function point(event) {
    const bounds = surface.getBoundingClientRect()
    const unit = n => Math.min(1, Math.max(0, n))
    return {x:unit((event.clientX-bounds.left)/bounds.width),
      y:unit((event.clientY-bounds.top)/bounds.height)}
  }

  function boxBetween(a, b) {
    return {x:Math.min(a.x,b.x), y:Math.min(a.y,b.y),
      width:Math.abs(a.x-b.x), height:Math.abs(a.y-b.y)}
  }

  function endDrag() {
    if (!drag) return
    const {id} = drag
    drag = null
    if (surface.hasPointerCapture(id)) surface.releasePointerCapture(id)
    drawBox(selection?.box)
  }

  function cancel({restore = true} = {}) {
    const hadPreview = !!candidate
    pending?.abort()
    pending = null
    busy = comparing = false
    endDrag()
    if (candidate) URL.revokeObjectURL(candidate.url)
    candidate = selection = null
    highlight(null)
    drawSelection()
    if (restore && hadPreview) display(state().result)
    message('')
    sync()
  }

  function setMode(value) {
    const next = value === 'sam-point' || value === 'sam' ? value : null
    if (mode && mode !== next) {
      cancel()
      el('save').hidden = !state().result
    }
    mode = next
    sync()
  }

  function reset(newImage = false) {
    cancel({restore:false})
    if (newImage) imageId = null
    firstVisit = true
    history.length = 0
    sync()
  }

  function begin() {
    pending?.abort()
    pending = new AbortController()
    busy = true
    comparing = false
    sync()
    return pending
  }

  function finish(job) {
    if (pending !== job) return
    pending = null
    busy = false
    sync()
  }

  async function requestMask(file, choice, job) {
    for (let attempt = 0; attempt < 2; attempt++) {
      if (!imageId) {
        message('正在用 EfficientSAM 分析原图…')
        const upload = await workspaceFetch('/sam/image', {method:'POST', body:file,
          headers:{'Content-Type':'application/octet-stream'}, signal:job.signal})
        if (!upload.ok) throw Error(await upload.text())
        const data = await upload.json()
        job.signal.throwIfAborted()
        imageId = data.id
      }
      const prompt = choice.points ? {points:choice.points, candidate:choice.index} : {box:choice.box}
      message(choice.points ? '正在识别点选对象…' : '正在识别框内对象…')
      const response = await workspaceFetch(choice.points ? '/sam/points' : '/sam/box', {method:'POST',
        headers:{'Content-Type':'application/json'}, body:JSON.stringify({id:imageId,...prompt}), signal:job.signal})
      if (response.status === 410 && !attempt) { imageId = null; continue }
      if (!response.ok) throw Error(await response.text())
      return response.blob()
    }
  }

  async function preview(choice) {
    const {source, file, result, transparent} = state()
    const previous = selection
    selection = choice
    drawSelection()
    const job = begin()
    const action = el('samAction').value
    try {
      if (!choice.masks[choice.index]) {
        const mask = await requestMask(file, choice, job)
        job.signal.throwIfAborted()
        choice.masks[choice.index] = mask
      }
      message('正在生成原尺寸预览…')
      const base = action === 'isolate' ? null : result?.image || (transparent !== false ? source : null)
      const previewKey = action + ':' + choice.index
      let blob = choice.previews?.get(previewKey)
      if (!blob) {
        blob = await compose({source,base,mask:choice.masks[choice.index],
          action:action === 'remove' ? 'remove' : 'keep',box:choice.box ?? null,id:imageId,signal:job.signal})
        job.signal.throwIfAborted()
        if (choice.points && blob.size <= maxCachedPreviewBytes) {
          choice.previews ??= new Map()
          // Only the current set of points is cached. Bound PNG memory on large originals.
          const cachedBytes = Array.from(choice.previews.values()).reduce((sum, png) => sum + png.size, 0)
          if (cachedBytes + blob.size > maxCachedPreviewBytes) choice.previews.clear()
          choice.previews.set(previewKey, blob)
        }
      }
      job.signal.throwIfAborted()
      const record = await openPng(blob)
      if (job.signal.aborted) { URL.revokeObjectURL(record.url); return }
      if (candidate) URL.revokeObjectURL(candidate.url)
      record.action = action
      candidate = record
      highlight(choice.points ? choice.masks[choice.index] : null)
      display(record, selectionName() + '后 · 待应用')
      message(choice.points ? '正在预览候选 ' + (choice.index + 1) + '。可切换轮廓，或继续在同一对象上补点。' : '可以切换框选前后，再应用或重新画框。')
    } catch (error) {
      if (!job.signal.aborted) {
        selection = previous
        drawSelection()
        if (candidate) {
          el('samAction').value = candidate.action
          display(candidate, selectionName() + '后 · 待应用')
        } else display(result)
        message(error.message || '未能生成选区，请重试。')
      }
    } finally { finish(job) }
  }

  surface.onpointerdown = event => {
    if (!mode || surface.hidden || busy || drag || event.button !== 0) return
    drag = {id:event.pointerId,start:point(event)}
    surface.setPointerCapture(event.pointerId)
    if (mode === 'sam') drawBox(boxBetween(drag.start,drag.start))
  }
  surface.onpointermove = event => {
    if (drag?.id === event.pointerId && mode === 'sam') drawBox(boxBetween(drag.start,point(event)))
  }
  surface.onpointerup = event => {
    if (drag?.id !== event.pointerId) return
    const selected = point(event)
    const box = boxBetween(drag.start,selected)
    endDrag()
    if (mode === 'sam-point') {
      const bounds = surface.getBoundingClientRect()
      if (Math.hypot(box.width * bounds.width, box.height * bounds.height) > 8) {
        message('请轻点对象。要平移画面，可按住空格再拖动。'); return
      }
      const points = selection?.points || []
      if (points.length >= 6) { message('每个对象最多 6 个点。可以撤回上一点，或清空后重选。'); return }
      preview({points:[...points, selected], index:0, masks:[]})
      return
    }
    const source = state().source
    if (box.width*source.naturalWidth < 2 || box.height*source.naturalHeight < 2) {
      message('请拖出矩形，围住要选择的对象。'); return
    }
    preview({box, index:0, masks:[]})
  }
  surface.onpointercancel = surface.onlostpointercapture = event => {
    if (drag?.id === event.pointerId) endDrag()
  }
  el('samAction').onchange = () => { if (selection && !busy) preview(selection) }
  candidateButtons.forEach((button, index) => {
    button.onclick = () => {
      if (!busy && selection?.points && index !== selection.index) preview({...selection,index})
    }
  })
  el('samBackPoint').onclick = () => {
    if (busy || !selection?.points) return
    if (selection.points.length === 1) cancel()
    else preview({points:selection.points.slice(0,-1), index:0, masks:[]})
  }
  el('samCompare').onclick = () => {
    if (!candidate || busy) return
    comparing = !comparing
    const before = state().result
    const beforeTitle = selectionName() + '前' + (before ? ' · ' + before.title : '')
    display(comparing ? before : candidate, comparing ? beforeTitle : selectionName() + '后 · 待应用')
    sync()
  }
  el('samCancel').onclick = () => cancel()
  el('samApply').onclick = () => {
    if (!candidate || busy) return
    const before = state().result
    history.push(before && {blob:before.blob, title:before.title, report:before.report})
    if (history.length > 8) history.shift()
    const record = candidate
    candidate = null
    cancel({restore:false})
    apply({...record,title:'EfficientSAM ' + selectionName() + '结果'})
    message('已应用。可继续' + selectionName() + '，或下载透明 PNG。')
    sync()
  }
  el('samUndo').onclick = async () => {
    if (!history.length || busy) return
    cancel()
    const before = history.at(-1), job = begin()
    try {
      let restored = null
      if (before) {
        restored = {...await openPng(before.blob), title:before.title, report:before.report}
        if (job.signal.aborted) { URL.revokeObjectURL(restored.url); return }
      }
      history.pop()
      commit(restored)
      message('已撤销上一次应用。')
    } catch (error) { if (!job.signal.aborted) message('无法读取先前的结果，请重试。') }
    finally { finish(job) }
  }
  return {sync,setMode,reset,endDrag,get active() {return !!mode}, get hasPending() {return busy || !!candidate}}
}
