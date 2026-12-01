import {createImageViewport} from '/image-viewport.js'
import {createSamPanel} from '/cutout-sam-panel.js'
import {composeSamSelection} from '/cutout-sam.js'
import {createCutoutHistory} from '/history.js'
import {workspaceFetch} from '/workspaceFetch.js'

export function startWorkbench(user) {
  const el = id => document.getElementById(id)
  const cutoutHistory = createCutoutHistory(user)
  el('save').addEventListener('click', e => { if (el('controls').disabled || choosing) e.preventDefault() })
  const canvas = el('source'), ctx = canvas.getContext('2d')
  let image, file, strokes = [], drawing = null, sourceURL, committed = null, sourceTransparent = null, revision = 0
  let refinement = null, comparingRefinement = false
  let preferredMode = 'manual', guidanceAvailable = false, portraitFamily = '本地模型'
  let previewImage, inspectionController, alphaRender, previewChoice, inspectionMessage = ''
  let backdrop = 'grid'
  let regions = [], draft = [], regionIndex = -1, newStrength = 1
  let materialActive = false, tracing = null, choosing = false, lastTool = 'off'
  let flattenPenPath
  let upscale
  let configReady = false
  let maxSourcePixels = 24_000_000
  const sam = createSamPanel({
    state:() => ({source:image,file,result:committed,transparent:sourceTransparent,
      locked:choosing || !!draft.length || !!drawing}),
    display:(record,title) => showPreview(record?.image || image, !!record, title || record?.title),
    commit:setCommitted,
    apply:commitNewResult,
    compose:composeSamSelection,
    onChange:syncRefineControls,
  })
  const regionKinds = {material:'material', glow:'glow', 'path-keep':'keep', 'path-remove':'remove'}
  const regionLabels = {material:'半透明', glow:'发光', keep:'保留路径', remove:'去除路径'}
  const toolHints = {
    keep:'沿需保留的部位涂抹。降低硬度可让笔缘渐变；降低不透明度可逐笔恢复。',
    erase:'涂抹要去除的背景。降低不透明度可逐笔减淡，适合虚焦或绘画软边。',
    hair:'沿发丝、毛尖或细叶边缘刷过，让笔刷同时覆盖前景和背景。手动模式先用路径或魔棒抠出大致轮廓。',
    wand:'在原图点击背景色。仅擦除与取样点连通的相近颜色，增大容差会覆盖更多色差。',
    'background-erase':'从要去掉的底色上起笔，沿边缘刷过。每一笔只擦除刷过范围内与起点颜色相近的像素。',
    quick:'在目标上刷过，在笔刷范围内选取与笔心颜色相近、相互连通的像素。用「加选」保留，或用「减选」剔除多余部分。',
    material:'圈出悬空的纱或扇面，避开皮肤和实体饰物。背景复杂时可调整现有材质的透底程度。',
    glow:'圈出光晕、光线和尾焰，尽量避开实心装饰，让光从原底色中渐淡。',
    'path-keep':'沿实体逐点或拖画。手动模式留下保留路径内的部分，重叠处以后画的路径为准，最后应用笔刷。',
    'path-remove':'圈出需要去掉的实心背景或镂空，用于修出干净的边界。',
  }
  function refining() { return el('mode').value === 'vitmatte' }
  function allowsRegions() { return ['auto','portrait','manual','vitmatte'].includes(el('mode').value) }
  function visibleRegion(region) { return !refining() || (region.kind || 'material') === 'material' }
  function pathTool() { return ['path-keep','path-remove'].includes(el('tool').value) }
  function penMode() { return pathTool() && el('pathMethod').value === 'pen' }
  const viewers = {}
  let syncing = false, activePane = 'result', inkFrame = 0, lastInkScale = 0
  let expanded = null
  function updateZoomBar(key, state) {
    const bar = el(key+'Zoom')
    bar.querySelector('[data-scale]').value = state.hasImage ? Math.round(state.scale * 100) + '%' : '—'
    for (const button of bar.querySelectorAll('button')) {
      const action = button.dataset.action
      button.disabled = !state.hasImage || (action === 'in' && !state.canZoomIn) || (action === 'out' && !state.canZoomOut)
      if (action === 'fit' || action === 'actual') button.setAttribute('aria-pressed', String(state.hasImage && (action === 'fit' ? state.fitting : !state.fitting && Math.abs(state.scale - 1) < 0.0001)))
    }
    if (key === 'source' && state.scale !== lastInkScale) {
      lastInkScale = state.scale
      if (!inkFrame && (regions.length || draft.length || strokes.some(s => s.tool === 'wand'))) inkFrame = requestAnimationFrame(() => {
        inkFrame = 0
        if (image) paint()
      })
    }
  }
  function syncView(key) {
    const other = key === 'source' ? 'result' : 'source'
    if (syncing || !el('linked').checked || !viewers[key]?.getState().hasImage || !viewers[other]?.getState().hasImage) return
    syncing = true
    try {
      viewers[other].setView(viewers[key].getView())
      updateZoomBar(other, viewers[other].getState())
    } finally { syncing = false }
  }
  function toggleExpanded(figure, button) {
    if (expanded) {
      if (expanded.figure.contains(el('inspectionTools'))) document.querySelector('.inspection-readout').before(el('inspectionTools'))
      expanded.figure.classList.remove('expanded')
      document.body.classList.remove('focus-preview')
      expanded.button.textContent = '展开查看'
      expanded.button.setAttribute('aria-expanded', 'false')
      expanded.button.focus({preventScroll:true})
      expanded = null
    } else {
      expanded = {figure, button}
      if (figure.contains(el('resultStage'))) figure.append(el('inspectionTools'))
      figure.classList.add('expanded')
      document.body.classList.add('focus-preview')
      button.textContent = '收起'
      button.setAttribute('aria-expanded', 'true')
      figure.querySelector('.stage').focus({preventScroll:true})
    }
  }
  document.addEventListener('keydown', e => {
    if (!expanded) return
    if (e.key === 'Escape') { e.preventDefault(); toggleExpanded(); return }
    if (e.key !== 'Tab') return
    const focusable = [...expanded.figure.querySelectorAll('button:not(:disabled),select:not(:disabled),input:not(:disabled),[tabindex="0"]')].filter(control => control.getClientRects().length)
    const first = focusable[0], last = focusable.at(-1)
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus() }
    if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus() }
  })
  function cancelDrawingForPan() {
    sam.endDrag()
    if (drawing) { strokes.pop(); drawing = null }
    if (tracing) { draft.length = tracing.startLength; tracing = null }
    syncRegionControls()
    if (image) paint()
  }
  for (const key of ['source','result']) {
    const stage = el(key+'Stage'), bar = el(key+'Zoom')
    bar.append(el('zoomTools').content.cloneNode(true))
    const viewport = createImageViewport(stage, el(key+'Surface'), {
      canPan: () => key === 'result' || (!sam.active && !materialActive && el('tool').value === 'off'),
      onCancelDrawing: key === 'source' ? cancelDrawingForPan : undefined,
      onInteraction: () => { activePane = key },
      onChange: state => { updateZoomBar(key, state); if (key === activePane) syncView(key) },
    })
    viewers[key] = viewport
    updateZoomBar(key, viewport.getState())
    bar.addEventListener('click', e => {
      const button = e.target.closest('button')
      if (!button) return
      activePane = key
      switch (button.dataset.action) {
        case 'in': viewport.zoomBy(Math.SQRT2); break
        case 'out': viewport.zoomBy(1 / Math.SQRT2); break
        case 'actual': viewport.actual(); break
        case 'fit': viewport.fit(); break
        case 'expand': toggleExpanded(bar.closest('figure'), button); break
      }
    })
  }
  el('linked').onchange = () => syncView(activePane)
  function resetViews(width, height) {
    syncing = true
    try {
      for (const viewport of Object.values(viewers)) viewport.setImageSize(width, height)
    } finally { syncing = false }
  }
  function showMode(mode) {
    if (mode !== 'vitmatte' && refinement) discardRefinement(true)
    sam.setMode(mode)
    el('mode').value = mode
    for (const button of document.querySelectorAll('[data-cutout-mode]')) {
      const value = button.dataset.cutoutMode
      const option = el('mode').querySelector('option[value="' + value + '"]')
      button.disabled = !option || option.disabled
      button.setAttribute('aria-pressed', String(value === mode))
      button.title = button.disabled ? '当前服务未加载此模型' : option.textContent
    }
    if (refining() && regionIndex >= 0 && !visibleRegion(regions[regionIndex])) regionIndex = -1
    el('modeHint').textContent = ({
      auto:el('portraitOption').disabled
        ? '本机可自动处理纯色背景素材。复杂场景需要本地抠图模型。带透明背景的图片导入后先检查边缘。'
        : '点击「开始自动精修」处理当前图片。复杂背景使用' + portraitFamily + '识别主体，纯色底素材按背景和光色分离。',
      subject:'从原图提取主体并清理边缘底色，适合商品或物件。',
      portrait:'点击「开始主体抠图」，用' + portraitFamily + '提取当前图片的主体。处理后可切换到智能框选修补局部。',
      modnet:file ? '从整张照片提取人物。完成后可以继续精修发丝和衣物边缘。' : '导入人像后，点击「开始快速人像抠图」。',
      vitmatte:'沿已有轮廓精修发丝和软边。薄纱或飘带需要重新估计透明度时，先在原图上圈出这些部位，再点「预览精修」。',
      sam:'在左侧原图上拖框，选择要提取、补回或移除的对象。右侧可以比较框选前后的效果。',
      'sam-point':'在左侧原图上点想选的对象，在右侧查看候选轮廓。范围不合适时，可切换候选或在同一对象上补点。',
      glow:'选择含实体的近纯色底图标或发光素材，抠图后可换底检查尾焰和粒子。',
      emission:'从黑底或近纯色底提取光线、火焰和粒子。请使用只含光效的原图。',
      manual:'从原图开始，点魔棒可去除连通底色。有「快速选择 · 加选」或保留路径时，从透明底开始选回主体。',
    })[mode]
    el('modelLabel').hidden = mode !== 'glow' || !guidanceAvailable
    el('example').hidden = mode !== 'glow' && mode !== 'emission'
    el('editTools').hidden = sam.active || mode === 'subject' || mode === 'modnet' || refining()
    el('runAuto').hidden = mode !== 'manual'
    el('run').hidden = sam.active
    el('run').textContent = ({auto:'开始自动精修', subject:'开始通用主体抠图', portrait:'开始主体抠图', modnet:'开始快速人像抠图', vitmatte:'预览精修'})[mode] || '开始抠图'
    el('materialTool').hidden = !allowsRegions()
    el('pathTools').disabled = el('pathTools').hidden = !allowsRegions()
    el('tool').value = 'off'
    setMaterialActive(false)
  }
  function setSingleDisabled(disabled) {
    el('controls').disabled = el('singleActions').disabled = disabled
  }
  async function configureUpscale(config) {
    if (!('upscale' in config)) {
      el('upscaleNotice').textContent = '请重启本地服务，然后刷新此页以使用高清放大。'
      return
    }
    try {
      const {createUpscaleWorkspace} = await import('/upscale.js')
      upscale = createUpscaleWorkspace(el, buildBatchZip, saveHistory)
      upscale.configure(config)
    } catch {
      el('upscaleNotice').textContent = '高清放大未能加载，请刷新后重试。'
    }
  }
  async function loadConfig() {
    try {
      const response = await workspaceFetch('/config')
      if (!response.ok) throw Error()
      const config = await response.json()
      if (config.max_source_pixels > 0) maxSourcePixels = config.max_source_pixels
      void configureUpscale(config)
      guidanceAvailable = !!config.model
      for (const [name, available] of [['subject', config.model], ['modnet', config.modnet], ['vitmatte', config.vitmatte]]) {
        const option = el(name+'Option')
        option.disabled = !available
        if (!available) option.textContent += '（未配置）'
      }
      el('samOption').disabled = !config.interactive_sam
      if (!config.interactive_sam) el('samOption').textContent = 'EfficientSAM · 智能框选（未配置）'
      el('samPointOption').disabled = !config.interactive_sam_points
      if (!config.interactive_sam_points) el('samPointOption').textContent = 'EfficientSAM · 点选对象（未启用）'
      portraitFamily = config.portrait_model_family || '本地模型'
      el('portraitOption').disabled = !config.portrait_model
      el('portraitOption').textContent = config.portrait_model ? portraitFamily + ' · 主体抠图' : '主体抠图（未配置）'
      el('batchModnet').disabled = !config.modnet
      if (!config.modnet) el('batchModnetInfo').textContent = '本机未配置 MODNet 快速人像模型'
      el('batchPortrait').disabled = !config.portrait_model
      el('batchPortraitInfo').textContent = config.portrait_model
        ? portraitFamily + ' · 从复杂背景中提取主体' : '本机未配置主体抠图模型'
      const models = [config.portrait_model && portraitFamily, config.interactive_sam && 'EfficientSAM',
        config.modnet && 'MODNet', config.vitmatte && 'ViTMatte-S', config.upscale && '高清放大'].filter(Boolean)
      const status = el('runtimeStatus')
      if (status) {
        status.textContent = models.length ? models.length + ' 个模型可用' : '手动工具可用'
        status.title = models.join('、') || '本机尚未配置模型'
        status.dataset.state = 'ready'
      }
      showMode(preferredMode)
      configReady = true
      setSingleDisabled(false)
      if (location.hash === '#batch') openBatch()
    } catch {
      if (el('runtimeStatus')) {
        el('runtimeStatus').textContent = '连接失败'
        el('runtimeStatus').dataset.state = 'error'
      }
      el('modeHint').textContent = '无法读取本地服务配置，请确认服务已启动后刷新页面。'
      el('upscaleNotice').textContent = el('modeHint').textContent
    }
  }
  loadConfig()
  for (const button of document.querySelectorAll('[data-cutout-mode]')) {
    button.addEventListener('click', () => {
      el('mode').value = button.dataset.cutoutMode
      el('mode').dispatchEvent(new Event('change'))
    })
  }
  for (const button of document.querySelectorAll('[data-view-mode]')) {
    button.addEventListener('click', () => {
      el('inspectionView').value = button.dataset.viewMode
      el('inspectionView').dispatchEvent(new Event('change'))
    })
  }
  function chooseBackdrop(value) {
    backdrop = value
    previewChoice = 'normal'
    el('inspectionView').value = 'normal'
    applyView()
  }
  for (const button of document.querySelectorAll('[data-backdrop]')) {
    button.addEventListener('click', () => chooseBackdrop(button.dataset.backdrop))
  }
  const customBackdrop = el('customBackdrop')
  for (const event of ['click','input','change']) {
    customBackdrop.addEventListener(event, () => chooseBackdrop('custom'))
  }
  function applyView() {
    const view = el('inspectionView').value
    for (const button of document.querySelectorAll('[data-view-mode]')) {
      const option = el('inspectionView').querySelector('option[value="' + button.dataset.viewMode + '"]')
      button.disabled = el('inspectionView').disabled || !option || option.disabled
      button.setAttribute('aria-pressed', String(button.dataset.viewMode === view))
    }
    el('result').hidden = !previewImage || view !== 'normal'
    el('inspectionCanvas').hidden = view !== 'inspect'
    el('alphaCanvas').hidden = view !== 'alpha'
    for (const button of document.querySelectorAll('[data-backdrop]')) {
      button.disabled = !previewImage
      button.setAttribute('aria-pressed', String(view === 'normal' && button.dataset.backdrop === backdrop))
    }
    customBackdrop.disabled = !previewImage
    customBackdrop.parentElement.dataset.selected = String(view === 'normal' && backdrop === 'custom')
    customBackdrop.title = '自选色 ' + customBackdrop.value.toUpperCase()
    el('resultStage').style.setProperty('--custom-backdrop', customBackdrop.value)
    el('resultStage').dataset.bg = view === 'inspect' ? 'inspection' : view === 'alpha' ? 'alpha' : backdrop
    const hint = el('inspectionHint')
    hint.textContent = view === 'alpha' ? '黑色为透明，白色为完全保留，灰色为半透明。'
      : view === 'normal' && !el('inspectOption').disabled ? '' : inspectionMessage
    hint.hidden = !hint.textContent
    if (view === 'alpha' && previewImage && !alphaRender) {
      const signal = inspectionController.signal, source = previewImage
      alphaRender = import('/cutout-inspection.js').then(({renderCutoutInspection}) => {
        if (!signal.aborted) return renderCutoutInspection(source, el('alphaCanvas'), {alphaOnly:true, signal})
      }).catch(() => {
        if (signal.aborted) return
        alphaRender = null
        if (el('inspectionView').value === 'alpha') {
          el('inspectionView').value = 'normal'
          inspectionMessage = '无法读取 Alpha，请重新导入图片。'
          applyView()
        }
      })
    }
  }
  async function showPreview(source, generated, title) {
    inspectionController?.abort()
    const controller = inspectionController = new AbortController()
    alphaRender = null
    el('alphaCanvas').width = el('alphaCanvas').height = 0
    previewImage = source
    const view = el('inspectionView'), hint = el('inspectionHint')
    view.value = previewChoice === 'alpha' ? 'alpha' : 'normal'
    view.disabled = false
    el('inspectOption').disabled = true
    el('previewTitle').textContent = title || (generated ? '抠图结果' : '导入预览')
    el('result').src = source.src
    el('resultSurface').hidden = false
    el('resultEmpty').hidden = true
    hint.hidden = false
    inspectionMessage = '正在检查透明边缘…'
    const previous = el('inspectionCanvas')
    previous.width = previous.height = 0
    applyView()
    try {
      const {renderCutoutInspection} = await import('/cutout-inspection.js')
      if (controller.signal.aborted) return
      const output = document.createElement('canvas')
      const {hasTransparency} = await renderCutoutInspection(source, output, {signal:controller.signal})
      if (controller.signal.aborted) return
      if (source === image) { sourceTransparent = hasTransparency; sam.sync() }
      if (hasTransparency) {
        output.id = 'inspectionCanvas'
        output.setAttribute('role', 'img')
        output.setAttribute('aria-label', '绿底红边预览')
        previous.replaceWith(output)
        el('inspectOption').disabled = false
        view.value = previewChoice || 'inspect'
        inspectionMessage = '红线沿可见像素外侧描 1 像素。切到 100% 可查看残留小点和镂空。'
      } else {
        inspectionMessage = '这张图没有透明像素。请先抠图，或直接导入带透明背景的 PNG、WebP。'
      }
      applyView()
    } catch (err) {
      if (!controller.signal.aborted) {
        if (source === image) { sourceTransparent = undefined; sam.sync() }
        inspectionMessage = '无法生成绿底红边预览。请重新导入图片或刷新页面重试。'
        applyView()
      }
    }
  }
  function setCommitted(record, display = true) {
    if (committed) URL.revokeObjectURL(committed.url)
    committed = record
    el('save').hidden = !record
    if (record) {
      el('save').href = record.url
      el('save').download = (file.name || '示例图').replace(/\.[^.]+$/, '') + '-抠图.png'
    } else { el('save').removeAttribute('href') }
    el('autoReport').hidden = true
    el('reviewAreas').replaceChildren()
    if (record?.report) showAutoReport(record.report)
    if (display && image) showPreview(record?.image || image, !!record, record?.title)
    syncRefineControls()
  }
  async function saveHistory(entry) {
    try {
      await cutoutHistory.save(entry)
      if (!el('historyWorkspace').hidden) void loadHistory(selectedHistoryId)
      return true
    } catch (error) {
      const warning = el('historySaveWarning')
      warning.textContent = '“' + entry.name + '”未能确认保存到历史记录。请下载 PNG 留存。'
      if (error.status === 409) warning.textContent += '请刷新工作台并确认当前账号。'
      warning.hidden = false
      return false
    }
  }
  function commitNewResult(record) {
    setCommitted(record)
    return saveHistory({name:file.name, mode:el('mode').selectedOptions[0].textContent, blob:record.blob})
  }
  function syncRefineControls() {
    const hasBase = !!committed || sourceTransparent === true
    const marking = !!draft.length || !!drawing || !!tracing || choosing
    const active = refining()
    el('refineShortcut').hidden = active || !hasBase || el('vitmatteOption').disabled
    el('refineShortcut').disabled = marking || sam.hasPending
    el('refinePanel').hidden = !active
    if (!active) return
    el('run').disabled = !file || !hasBase || marking || !!refinement
    el('materialTool').disabled = !file || !hasBase || choosing || !!refinement
    el('refineCompare').hidden = el('refineApply').hidden = el('refineDiscard').hidden = !refinement
    el('refineCompare').setAttribute('aria-pressed', String(comparingRefinement))
    el('refineCompare').textContent = comparingRefinement ? '看精修后' : '看精修前'
    el('refineUndo').hidden = !!refinement || !committed?.refined
    el('save').hidden = !committed || !!refinement
    el('refineHint').textContent = refinement ? '检查发丝和薄纱，满意后应用。'
      : !file ? '请导入带透明背景的图片，或先用其他方式抠出主体。'
      : !hasBase && sourceTransparent === null ? '正在检查原图透明度…'
      : !hasBase ? '这张图还没有抠图轮廓。请先用 MODNet、BiRefNet 或智能选区抠出主体，再来精修。'
      : ''
  }
  function discardRefinement(restore) {
    if (!refinement) return
    URL.revokeObjectURL(refinement.url)
    refinement = null
    comparingRefinement = false
    if (restore && image) showPreview(committed?.image || image, !!committed, committed?.title)
    el('save').hidden = !committed
    syncRefineControls()
  }
  async function loadPngRecord(blob, title) {
    const output = new Image(), url = URL.createObjectURL(blob)
    output.src = url
    try { await output.decode() } catch (err) { URL.revokeObjectURL(url); throw err }
    return {blob, image:output, url, title}
  }
  el('refineShortcut').onclick = () => {
    if (sam.hasPending || el('refineShortcut').disabled) return
    preferredMode = 'vitmatte'
    showMode(preferredMode)
    el('status').textContent = ''
  }
  el('refineCompare').onclick = () => {
    if (!refinement) return
    comparingRefinement = !comparingRefinement
    const before = committed?.image || image
    showPreview(comparingRefinement ? before : refinement.image, true,
      comparingRefinement ? '精修前 · ' + (committed?.title || '导入图片') : refinement.title)
    syncRefineControls()
  }
  el('refineApply').onclick = () => {
    if (!refinement) return
    const record = refinement
    refinement = null
    comparingRefinement = false
    const base = committed && {blob:committed.blob, title:committed.title, report:committed.report}
    sam.reset()
    commitNewResult({...record, title:'ViTMatte-S 精修结果', refined:true, before:base})
    el('status').textContent = '精修已应用，可以下载原尺寸透明 PNG。'
  }
  el('refineDiscard').onclick = () => {
    discardRefinement(true)
    el('status').textContent = '已回到精修前。'
  }
  el('refineUndo').onclick = async () => {
    if (!committed?.refined || refinement) return
    const before = committed.before
    setSingleDisabled(true)
    try {
      const restored = before && {...await loadPngRecord(before.blob, before.title), report:before.report}
      setCommitted(restored)
      el('status').textContent = '已撤销精修。'
    } catch { el('status').textContent = '无法读取精修前的结果，请重试。' }
    finally { setSingleDisabled(false) }
  }
  function discardDownload() {
    sam.reset()
    setCommitted(null, false)
  }
  function showAutoReport(info) {
    if (!info) return
    el('strategy').textContent = info.strategy || ''
    el('review').textContent = info.review || ''
    el('review').hidden = !info.review
    const areas = Array.isArray(info.areas) ? info.areas.slice(0, 3) : []
    for (const area of areas) {
      if (!area || ![area.x,area.y,area.width,area.height].every(Number.isFinite)
        || area.width <= 0 || area.height <= 0) continue
      const button = document.createElement('button')
      button.type = 'button'
      button.textContent = '看第 ' + (el('reviewAreas').childElementCount + 1) + ' 处'
      button.onclick = () => {
        const stage = el('resultStage'), viewport = viewers.result
        const scale = 0.8 * Math.min(stage.clientWidth / (area.width * image.naturalWidth),
          stage.clientHeight / (area.height * image.naturalHeight))
        activePane = 'result'
        viewport.setView({fitting:false, centerX:area.x+area.width/2, centerY:area.y+area.height/2,
          scale:Math.max(viewport.getState().fitScale, scale)})
        updateZoomBar('result', viewport.getState())
        syncView('result')
      }
      el('reviewAreas').append(button)
    }
    el('autoReport').hidden = !(info.strategy || info.review || el('reviewAreas').childElementCount)
  }
  function clearResult() {
    if (refining()) {
      discardRefinement(true)
      return
    }
    discardDownload()
    if (image && previewImage !== image) showPreview(image, false)
  }
  function setRunDisabled(disabled) {
    el('run').disabled = el('runAuto').disabled = disabled
    sam.sync()
  }
  function syncRegionControls() {
    const select = el('regionList')
    select.replaceChildren(new Option('新选区', '-1'), ...regions.flatMap((r, i) => visibleRegion(r)
      ? [new Option('选区 ' + (i + 1) + ' · ' + regionLabels[r.kind || 'material'], String(i))] : []))
    select.value = String(regionIndex)
    select.disabled = !!draft.length
    el('strength').value = Math.round(100 * (regions[regionIndex]?.strength ?? newStrength))
    const kind = regionIndex < 0 ? regionKinds[el('tool').value] : regions[regionIndex].kind || 'material'
    el('strengthLabel').textContent = ({material:'透底强度', glow:'发光提取强度', keep:'保留强度', remove:'去除强度'})[kind] || '强度'
    el('strengthValue').textContent = el('strength').value + '%'
    el('pathMethod').disabled = !!draft.length
    el('finishRegion').disabled = !canCloseDraft()
    el('undoPoint').disabled = !draft.length
    el('removeRegion').textContent = draft.length ? '取消本次圈选' : '删除选区'
    el('removeRegion').disabled = !draft.length && regionIndex < 0
    el('materialTool').disabled = !image || choosing
    setRunDisabled(!image || choosing || !!draft.length || !!drawing)
  }
  function setMaterialActive(active) {
    materialActive = active
    const tool = lastTool = el('tool').value
    const brush = ['keep','erase','hair'].includes(tool)
    const colorBrush = tool === 'background-erase' || tool === 'quick'
    draft = []; tracing = null
    el('materialTool').setAttribute('aria-pressed', String(tool === 'material'))
    el('materialPanel').hidden = !active
    el('pathMethodLabel').hidden = !pathTool()
    el('pathHint').textContent = penMode()
      ? '点击放置角点，按住拖动拉出曲线手柄。点回首个锚点，或点击「完成圈选」闭合路径。'
      : '沿边缘拖画一圈后松开，或逐点标记后点「完成圈选」。'
    el('quickActionLabel').hidden = tool !== 'quick'
    el('sizeLabel').hidden = !brush && !colorBrush
    el('hardnessLabel').hidden = !brush
    el('opacityLabel').hidden = !brush && !colorBrush && tool !== 'wand'
    el('toleranceLabel').hidden = !colorBrush && tool !== 'wand'
    el('toolHint').textContent = toolHints[tool] || ''
    el('toolHint').hidden = !toolHints[tool]
    el('sourceStage').classList.toggle('editing', tool !== 'off')
    syncRegionControls()
    if (image) paint()
  }
  function drawRegion(points, selected, number, kind, closeDraft = false) {
    if (!points.length) return
    const pixel = canvas.width / Math.max(1, canvas.getBoundingClientRect().width)
    const first = points[0]
    ctx.save()
    ctx.beginPath()
    ctx.moveTo(first.x * canvas.width, first.y * canvas.height)
    for (const p of points.slice(1)) ctx.lineTo(p.x * canvas.width, p.y * canvas.height)
    if (number || closeDraft) ctx.closePath()
    const color = ({glow:'#ffad37', keep:'#14c17d', remove:'#f55766', material:'#16b8de'})[kind || 'material']
    ctx.fillStyle = color + (selected ? '38' : '18')
    ctx.fill()
    ctx.lineWidth = (selected ? 2.5 : 1.5) * pixel
    ctx.strokeStyle = color
    ctx.stroke()
    const x = first.x * canvas.width, y = first.y * canvas.height
    ctx.fillStyle = '#064c66'
    ctx.beginPath(); ctx.arc(x,y,(number ? 9 : 3.5)*pixel,0,Math.PI*2); ctx.fill()
    if (number) {
      ctx.fillStyle = 'white'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'
      ctx.font = 12*pixel + 'px sans-serif'; ctx.fillText(number,x,y)
    }
    ctx.restore()
  }
  function drawPenGuides() {
    const unit = canvas.width / Math.max(1, canvas.getBoundingClientRect().width)
    ctx.save()
    ctx.strokeStyle = '#164838'; ctx.lineWidth = unit
    for (const [index, node] of draft.entries()) {
      const x = node.x * canvas.width, y = node.y * canvas.height
      if (node.handle) {
        const dx = (node.handle.x - node.x) * canvas.width, dy = (node.handle.y - node.y) * canvas.height
        ctx.beginPath(); ctx.moveTo(x-dx, y-dy); ctx.lineTo(x+dx, y+dy); ctx.stroke()
        for (const sign of [-1, 1]) {
          ctx.beginPath(); ctx.arc(x + sign*dx, y + sign*dy, 2.7*unit, 0, Math.PI*2)
          ctx.fillStyle='#ffda81'; ctx.fill(); ctx.stroke()
        }
      }
      const radius = (index === 0 ? 4.5 : 3) * unit
      ctx.fillStyle = index === 0 ? '#ffe398' : '#fff'
      ctx.beginPath(); ctx.rect(x-radius, y-radius, radius*2, radius*2); ctx.fill(); ctx.stroke()
    }
    ctx.restore()
  }
  function paint() {
    ctx.clearRect(0, 0, canvas.width, canvas.height)
    for (const stroke of el('editTools').hidden ? [] : strokes) {
      ctx.save()
      const p = stroke.points[0], x = p.x * canvas.width, y = p.y * canvas.height
      if (stroke.tool === 'wand') {
        const pixel = canvas.width / Math.max(1, canvas.getBoundingClientRect().width)
        ctx.strokeStyle = '#ff465d'; ctx.lineWidth = 2 * pixel
        ctx.beginPath(); ctx.arc(x, y, 6 * pixel, 0, 2 * Math.PI)
        ctx.moveTo(x - 9 * pixel, y); ctx.lineTo(x + 9 * pixel, y)
        ctx.moveTo(x, y - 9 * pixel); ctx.lineTo(x, y + 9 * pixel)
        ctx.stroke(); ctx.restore(); continue
      }
      ctx.strokeStyle = ctx.fillStyle = stroke.tool === 'hair' ? '#de8e06' : stroke.erase ? '#ed3e50' : '#07b671'
      ctx.globalAlpha = .16 + .49 * (stroke.opacity ?? 1)
      const diameter = stroke.width * Math.min(canvas.width, canvas.height)
      const softness = 1 - (stroke.hardness ?? 1)
      ctx.lineWidth = diameter * (1 - .4 * softness)
      if (softness > 0) ctx.filter = 'blur(' + (diameter * softness * .12) + 'px)'
      ctx.lineJoin = ctx.lineCap = 'round'
      ctx.beginPath()
      if (stroke.points.length === 1) {
        ctx.arc(p.x * canvas.width, p.y * canvas.height, ctx.lineWidth / 2, 0, 2 * Math.PI)
        ctx.fill()
      } else {
        ctx.moveTo(p.x * canvas.width, p.y * canvas.height)
        for (const q of stroke.points.slice(1)) ctx.lineTo(q.x * canvas.width, q.y * canvas.height)
        ctx.stroke()
      }
      ctx.restore()
    }
    if (allowsRegions()) {
      regions.forEach((region, i) => {
        if (visibleRegion(region)) drawRegion(region.points, materialActive && i === regionIndex, i+1, region.kind)
      })
      if (materialActive && draft.length) {
        const curve = penMode()
        const closeDraft = curve && canCloseDraft()
        const points = curve ? flattenPenPath(draft, image.naturalWidth, image.naturalHeight, closeDraft, pointBudget()) : draft
        drawRegion(points, true, null, regionKinds[el('tool').value], closeDraft)
        if (curve) drawPenGuides()
      }
    }
    el('undo').disabled = !strokes.length
  }
  async function choose(next, example = false) {
    if (!next || el('controls').disabled) return
    if (next.type && !['image/png','image/jpeg','image/webp'].includes(next.type)) { el('status').textContent = '请选择 PNG、JPEG 或 WebP 图片'; return }
    if (next.size > 32 * 1024 * 1024) { el('status').textContent = '请选择 32 MB 以内的图片'; return }
    const token = ++revision, url = URL.createObjectURL(next), candidate = new Image()
    choosing = true
    setRunDisabled(true)
    el('materialTool').disabled = true
    candidate.src = url
    try {
      await candidate.decode()
      if (token !== revision) { URL.revokeObjectURL(url); return }
      if (candidate.naturalWidth * candidate.naturalHeight > maxSourcePixels) throw Error('图片不能超过 ' + maxSourcePixels.toLocaleString() + ' 像素')
      if (Math.max(candidate.naturalWidth, candidate.naturalHeight) > 8192) throw Error('图片单边不能超过 8192 像素')
      discardRefinement(false)
      setCommitted(null, false)
      sourceTransparent = null
      if (sourceURL) URL.revokeObjectURL(sourceURL)
      sourceURL = url; file = next; image = candidate; strokes = []; drawing = null
      regions = []; regionIndex = -1; newStrength = 1; choosing = false; previewChoice = null
      sam.reset(true)
      el('importName').textContent = file.name
      el('importName').title = file.name
      el('sourcePhoto').src = url
      showMode(example ? 'glow' : preferredMode)
      const scale = Math.min(1, 1500 / Math.max(image.naturalWidth, image.naturalHeight))
      canvas.width = Math.max(1, Math.round(image.naturalWidth * scale))
      canvas.height = Math.max(1, Math.round(image.naturalHeight * scale))
      el('size').textContent = image.naturalWidth + ' × ' + image.naturalHeight
      canvas.hidden = el('sourceSurface').hidden = false
      resetViews(image.naturalWidth, image.naturalHeight)
      el('sourceEmpty').hidden = true
      el('status').textContent = ''
      paint()
      await showPreview(candidate, false)
    } catch (err) {
      URL.revokeObjectURL(url)
      if (token !== revision) return
      choosing = false
      syncRegionControls()
      el('status').textContent = err.message.includes('像素') ? err.message : '请选择可读取的 PNG、JPEG 或 WebP 图片'
    }
  }
  function position(e, clamp = true) {
    const bounds = canvas.getBoundingClientRect()
    const unit = x => Math.round(10000 * (clamp ? Math.min(1, Math.max(0, x)) : x)) / 10000
    return {x:unit((e.clientX-bounds.left)/bounds.width), y:unit((e.clientY-bounds.top)/bounds.height)}
  }
  function pointBudget() {
    return Math.min(512, 4096 - regions.reduce((count, region) => count + region.points.length, 0))
  }
  function canCloseDraft() {
    return draft.length >= 3 || (penMode() && draft.length === 2 && draft.some(node => node.handle))
  }
  function finishRegion() {
    if (!canCloseDraft()) return
    const points = penMode() ? flattenPenPath(draft, image.naturalWidth, image.naturalHeight, true, pointBudget()) : draft
    const area = points.reduce((sum, p, i) => {
      const next = points[(i+1) % points.length]
      return sum + p.x * next.y - next.x * p.y
    }, 0)
    if (Math.abs(area) < 1e-8) {
      el('status').textContent = '请沿轮廓圈出有面积的区域，再完成圈选。'
      return
    }
    const kind = regionKinds[el('tool').value]
    const region = {points, strength:newStrength}
    if (kind !== 'material') region.kind = kind
    regions.push(region)
    regionIndex = regions.length - 1
    draft = []
    clearResult(); syncRegionControls(); paint()
    el('status').textContent = '选区 ' + (regionIndex+1) + ' 已完成。可继续圈选，或点击「' + el('run').textContent + '」查看效果。'
  }
  function startRegion(e) {
    const curve = penMode()
    if (curve && !flattenPenPath) { el('status').textContent = '正在准备曲线钢笔…'; return }
    const p = position(e), box = canvas.getBoundingClientRect()
    if (curve && canCloseDraft() && Math.hypot((p.x - draft[0].x) * box.width, (p.y - draft[0].y) * box.height) <= 7) {
      finishRegion(); return
    }
    const budget = pointBudget()
    if (regions.length >= 16 || budget < 3 || draft.length >= budget) {
      el('status').textContent = '已达到圈选上限，请完成当前选区或删除已有选区。'
      return
    }
    tracing = {id:e.pointerId, startX:e.clientX, startY:e.clientY, startLength:draft.length, dragged:false, budget, curve}
    regionIndex = -1
    draft.push(p)
    canvas.setPointerCapture(e.pointerId)
    syncRegionControls(); paint()
    el('status').textContent = curve ? '继续添加锚点，或点回首点闭合路径。' : '继续点出轮廓，或沿原图拖画。'
  }
  function extendRegion(e) {
    if (tracing.id !== e.pointerId) return
    if (!tracing.dragged && Math.hypot(e.clientX-tracing.startX, e.clientY-tracing.startY) < 5) return
    tracing.dragged = true
    if (tracing.curve) {
      draft[draft.length-1].handle = position(e, false)
      return
    }
    const p = position(e), last = draft[draft.length-1], box = canvas.getBoundingClientRect()
    if (Math.hypot((p.x-last.x)*box.width, (p.y-last.y)*box.height) < 2) return
    // Keep the full contour when a long drag produces many pointer samples.
    if (draft.length >= tracing.budget) {
      const prefix = draft.slice(0, tracing.startLength)
      draft = prefix.concat(draft.slice(tracing.startLength).filter((_, i) => i%2 === 0))
      if (draft.length >= tracing.budget) return
    }
    draft.push(p)
  }
  canvas.onpointerdown = e => {
    if (el('controls').disabled || choosing || drawing || tracing || !image || e.button !== 0) return
    if (materialActive) { startRegion(e); return }
    const tool = el('tool').value
    if (tool === 'off') return
    const remaining = 8192 - strokes.reduce((n, stroke) => n + stroke.points.length, 0)
    if (remaining < 1 || strokes.length >= 128) { el('status').textContent = '标记过多，请撤销部分笔画'; return }
    const erase = ['erase','wand','background-erase'].includes(tool) || (tool === 'quick' && el('quickAction').value === 'subtract')
    const stroke = {width:+el('brush').value/100, erase, points:[position(e)]}
    if (tool !== 'keep' && tool !== 'erase') stroke.tool = tool
    if (['wand','background-erase','quick'].includes(tool)) stroke.tolerance = +el('tolerance').value/100
    else if (+el('hardness').value < 100) stroke.hardness = +el('hardness').value/100
    if (+el('opacity').value < 100) stroke.opacity = +el('opacity').value/100
    drawing = {id:e.pointerId, remaining, stroke}
    canvas.setPointerCapture(e.pointerId); strokes.push(drawing.stroke); setRunDisabled(true); paint()
  }
  canvas.onpointermove = e => {
    if (tracing) {
      const samples = e.getCoalescedEvents?.() ?? []
      for (const sample of samples) extendRegion(sample)
      extendRegion(e)
      paint()
      return
    }
    if (drawing?.id !== e.pointerId || drawing.stroke.tool === 'wand' || drawing.stroke.points.length >= drawing.remaining) return
    drawing.stroke.points.push(position(e)); paint()
  }
  function endPointer(e) {
    if (drawing?.id === e.pointerId) {
      drawing = null
      if (e.type === 'pointerup') {
        clearResult()
        el('status').textContent = '标记完成后再次点击「' + el('run').textContent + '」。'
      } else {
        strokes.pop()
      }
      syncRegionControls(); paint()
    }
    if (tracing?.id !== e.pointerId) return
    const gesture = tracing
    if (e.type === 'pointerup') extendRegion(e)
    else draft.length = gesture.startLength
    tracing = null
    if (e.type === 'pointerup' && gesture.dragged && !gesture.curve && draft.length >= 3) finishRegion()
    syncRegionControls(); paint()
  }
  canvas.onpointerup = canvas.onpointercancel = canvas.onlostpointercapture = endPointer
  el('pathMethod').onchange = async () => {
    setMaterialActive(true)
    if (penMode() && !flattenPenPath) {
      try {
        flattenPenPath = (await import('/cutout-pen.js')).flattenPenPath
      } catch {
        el('pathMethod').value = 'free'
        setMaterialActive(!!regionKinds[el('tool').value])
        el('status').textContent = '曲线钢笔加载失败，请刷新工作台后重试。'
      }
    }
  }
  el('materialTool').onclick = () => {
    if (draft.length) { el('status').textContent = '请先完成或取消本次圈选。'; return }
    el('tool').value = el('tool').value === 'material' ? 'off' : 'material'
    el('tool').onchange()
  }
  el('tool').onchange = () => {
    if (draft.length) {
      el('tool').value = lastTool
      el('status').textContent = '请先完成或取消本次圈选，再切换工具。'
      return
    }
    const kind = regionKinds[el('tool').value]
    if (kind !== (regions[regionIndex]?.kind || 'material')) regionIndex = -1
    if (regionIndex === -1 && kind !== regionKinds[lastTool]) newStrength = 1
    setMaterialActive(!!kind)
  }
  el('regionList').onchange = e => {
    regionIndex = +e.target.value
    if (regionIndex >= 0) {
      const kind = regions[regionIndex].kind || 'material'
      el('tool').value = Object.keys(regionKinds).find(name => regionKinds[name] === kind)
    }
    setMaterialActive(true)
  }
  for (const id of ['brush','hardness','opacity','tolerance']) {
    el(id).oninput = e => { document.querySelector('output[for="' + id + '"]').value = e.target.value + '%' }
  }
  el('strength').oninput = e => {
    const strength = +e.target.value / 100
    if (regionIndex < 0) newStrength = strength
    else { regions[regionIndex].strength = strength; clearResult() }
    el('strengthValue').textContent = e.target.value + '%'
  }
  el('finishRegion').onclick = finishRegion
  el('undoPoint').onclick = () => {
    if (tracing) return
    draft.pop(); syncRegionControls(); paint()
  }
  el('removeRegion').onclick = () => {
    if (tracing) return
    if (draft.length) draft = []
    else if (regionIndex >= 0) {
      regions.splice(regionIndex, 1)
      regionIndex = -1
      clearResult()
    }
    el('status').textContent = ''
    syncRegionControls(); paint()
  }
  el('undo').onclick = () => { if (!drawing) { strokes.pop(); clearResult(); paint() } }
  let batchStudio
  let historyRevision = 0, historyPreviewURL, selectedHistoryId
  const historyDate = new Intl.DateTimeFormat('zh-CN', {year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit'})
  function clearHistoryPreview() {
    el('historyDownload').hidden = true
    el('historyDownload').removeAttribute('href')
    el('historyImage').hidden = true
    el('historyImage').removeAttribute('src')
    if (historyPreviewURL) URL.revokeObjectURL(historyPreviewURL)
    historyPreviewURL = undefined
  }
  async function previewHistory(entry, button) {
    const token = ++historyRevision
    selectedHistoryId = entry.id
    const list = el('historyList')
    list.querySelector('[aria-current]')?.removeAttribute('aria-current')
    button.setAttribute('aria-current', 'true')
    clearHistoryPreview()
    el('historyName').textContent = entry.name
    el('historyInfo').textContent = entry.kind === 'upscale'
      ? entry.width + ' × ' + entry.height + ' → ' + entry.outputWidth + ' × ' + entry.outputHeight + ' px · 用时 ' + entry.duration
      : ''
    el('historyPreviewStatus').textContent = '正在读取结果…'
    const remove = el('historyDelete')
    remove.disabled = false
    remove.onclick = async () => {
      if (!confirm('删除“' + entry.name + '”的这条历史记录？')) return
      remove.disabled = true
      try {
        await cutoutHistory.remove(entry.id)
        if (!el('historyWorkspace').hidden) await loadHistory()
      } catch (error) {
        if (token !== historyRevision) return
        remove.disabled = false
        el('historyStatus').textContent = error.status === 409 ? '账号已变化，请刷新工作台。' : '删除失败，请重试。'
      }
    }
    try {
      const blob = await cutoutHistory.getBlob(entry.id)
      if (token !== historyRevision) return
      if (!blob) throw Error()
      historyPreviewURL = URL.createObjectURL(blob)
      const image = el('historyImage'), link = el('historyDownload')
      image.src = link.href = historyPreviewURL
      link.download = entry.downloadName || (entry.name.replace(/\.[^.]+$/, '') || '图片') + '-抠图.png'
      link.hidden = false
      await image.decode()
      if (token !== historyRevision) return
      image.hidden = false
      el('historyPreviewStatus').textContent = ''
    } catch (error) {
      if (token === historyRevision) el('historyPreviewStatus').textContent = error.status === 409
        ? '账号已变化，请刷新工作台。' : '无法预览这条记录，可重新选择后重试。'
    }
  }
  async function loadHistory(preferredId) {
    const token = ++historyRevision
    clearHistoryPreview()
    el('historyRetry').hidden = el('historyContent').hidden = true
    el('historyList').replaceChildren()
    el('historyStatus').textContent = '正在读取历史记录…'
    try {
      const filter = el('historyFilter').value
      const all = await cutoutHistory.list()
      const entries = all.filter(entry => filter === 'all' || (entry.kind || 'cutout') === filter)
      if (token !== historyRevision) return
      if (!entries.length) {
        selectedHistoryId = undefined
        const label = filter === 'all' ? '图片处理' : filter === 'upscale' ? '高清放大' : '抠图'
        el('historyStatus').textContent = '还没有' + label + '记录。新完成的结果会自动出现在这里。'
        return
      }
      const rows = document.createDocumentFragment()
      for (const entry of entries) {
        const row = document.createElement('li'), button = document.createElement('button')
        const name = document.createElement('strong'), meta = document.createElement('small')
        name.textContent = name.title = entry.name
        const operation = entry.kind === 'upscale'
          ? '高清放大 · ' + entry.scale + '× · ' + (entry.model === 'fast' ? '轻量快速' : '精细')
          : (entry.batch ? '批量抠图' : '单张抠图') + ' · ' + entry.mode
        meta.textContent = operation + ' · ' + historyDate.format(entry.createdAt)
        button.type = 'button'
        button.append(name, meta)
        button.onclick = () => previewHistory(entry, button)
        row.append(button)
        rows.append(row)
      }
      el('historyList').append(rows)
      el('historyContent').hidden = false
      el('historyStatus').textContent = '共 ' + entries.length + ' 条记录'
      const index = Math.max(0, entries.findIndex(entry => entry.id === preferredId))
      await previewHistory(entries[index], el('historyList').children[index].querySelector('button'))
    } catch (error) {
      if (token !== historyRevision) return
      if (error.status === 409) {
        el('historyStatus').textContent = '账号已变化，请刷新工作台后查看历史。'
        return
      }
      el('historyStatus').textContent = '无法读取本机历史库，请确认图片工作台服务正在运行后重试。'
      el('historyRetry').hidden = false
    }
  }
  el('historyRetry').onclick = () => loadHistory()
  el('historyFilter').onchange = () => showWorkspace('history')
  function showWorkspace(workspace) {
    if (expanded) toggleExpanded()
    el('singleWorkspace').hidden = el('singleActions').hidden = el('importName').hidden = workspace !== 'single'
    el('batchWorkspace').hidden = workspace !== 'batch'
    el('upscaleWorkspace').hidden = workspace !== 'upscale'
    el('historyWorkspace').hidden = workspace !== 'history'
    el('openSingle').setAttribute('aria-pressed', String(workspace === 'single'))
    el('openBatch').setAttribute('aria-pressed', String(workspace === 'batch'))
    el('openUpscale').setAttribute('aria-pressed', String(workspace === 'upscale'))
    el('openHistory').setAttribute('aria-pressed', String(workspace === 'history'))
    if (workspace === 'history') void loadHistory()
    else { ++historyRevision; clearHistoryPreview() }
    const url = new URL(location.href)
    if (workspace === 'history' && el('historyFilter').value !== 'all') url.hash = 'history-' + el('historyFilter').value
    else if (workspace !== 'single') url.hash = workspace
    else if (['#batch','#history','#history-upscale','#history-cutout','#upscale'].includes(url.hash)) url.hash = ''
    if (url.href !== location.href) history.replaceState(history.state, '', url)
  }
  function openBatch(files = []) {
    if (!configReady) return
    batchStudio ??= createBatchCutout(el, saveHistory, workspaceFetch)
    showWorkspace('batch')
    batchStudio.add(files)
  }
  el('openSingle').onclick = () => showWorkspace('single')
  el('openBatch').onclick = () => openBatch()
  el('openUpscale').onclick = () => showWorkspace('upscale')
  el('openHistory').onclick = () => showWorkspace('history')
  function followWorkspaceLink() {
    const workspace = location.hash.slice(1)
    if (['history', 'history-upscale', 'history-cutout'].includes(workspace)) {
      el('historyFilter').value = workspace.split('-')[1] || 'all'
      showWorkspace('history')
    } else if (workspace === 'batch') openBatch()
    else showWorkspace(workspace === 'upscale' ? 'upscale' : 'single')
  }
  followWorkspaceLink()
  window.addEventListener('hashchange', followWorkspaceLink)
  for (const id of ['importFile','sourceEmpty','resultEmpty']) el(id).onclick = () => el('file').click()
  el('file').onchange = e => {
    const files = Array.from(e.target.files)
    e.target.value = ''
    if (files.length > 1) openBatch(files)
    else choose(files[0])
  }
  function hasFiles(transfer) { return Array.from(transfer?.types ?? []).includes('Files') }
  function canImportHere() {
    if (!el('upscaleWorkspace').hidden) return !!upscale && !el('upscaleAdd').disabled
    if (!el('batchWorkspace').hidden) return configReady && !el('batchAdd').disabled
    return !el('controls').disabled && !drawing && !tracing
  }
  function importDropped(files) {
    if (!files?.length || !canImportHere()) return
    if (!el('upscaleWorkspace').hidden) { upscale.addFiles(files); return }
    if (files.length > 1 || !el('batchWorkspace').hidden) { openBatch(Array.from(files)); return }
    const supported = [...files].find(f => /^(image\/(png|jpeg|webp))$/i.test(f.type) || (!f.type && /\.(png|jpe?g|webp)$/i.test(f.name)))
    if (!el('historyWorkspace').hidden) showWorkspace('single')
    if (supported) choose(supported)
    else el('status').textContent = '请选择 PNG、JPEG 或 WebP 图片'
  }
  const overlay = el('dropOverlay')
  let dragDepth = 0
  function hideDrop() { dragDepth = 0; overlay.hidden = true }
  window.addEventListener('dragenter', e => {
    if (!hasFiles(e.dataTransfer)) return
    e.preventDefault()
    dragDepth++
    overlay.hidden = !canImportHere()
  })
  window.addEventListener('dragover', e => {
    if (!hasFiles(e.dataTransfer)) return
    e.preventDefault()
    e.dataTransfer.dropEffect = canImportHere() ? 'copy' : 'none'
  })
  window.addEventListener('dragleave', () => {
    if (dragDepth && --dragDepth === 0) hideDrop()
  })
  window.addEventListener('drop', e => {
    hideDrop()
    if (!hasFiles(e.dataTransfer) && !e.dataTransfer?.files.length) return
    e.preventDefault()
    importDropped(e.dataTransfer.files)
  })
  window.addEventListener('dragend', hideDrop)
  window.addEventListener('blur', hideDrop)
  window.addEventListener('paste', e => {
    if (!e.clipboardData?.files.length || !canImportHere()) return
    e.preventDefault()
    importDropped(e.clipboardData.files)
  })
  el('mode').onchange = e => {
    if (e.target.value === 'vitmatte' && (sam.hasPending || draft.length)) {
      e.target.value = preferredMode
      el('status').textContent = sam.hasPending ? '请先应用或取消当前的智能选区，再精修边缘。' : '请先完成或取消本次圈选。'
      return
    }
    preferredMode = e.target.value
    showMode(preferredMode)
    if (image) paint()
    el('status').textContent = ''
  }
  el('inspectionView').onchange = () => { previewChoice = el('inspectionView').value; applyView() }
  el('model').onchange = clearResult
  el('run').onclick = runCutout
  el('runAuto').onclick = () => {
    if (el('controls').disabled || el('runAuto').disabled) return
    showMode('auto')
    clearResult()
    runCutout()
  }
  async function runCutout() {
    if (el('controls').disabled || el('run').disabled || sam.active) return
    setSingleDisabled(true)
    const mode = el('mode').value, guided = mode === 'glow' && el('model').checked
    el('status').textContent = mode === 'auto' ? '正在本机分析图像并精修边缘，大图可能需要几分钟…'
      : mode === 'subject' ? '正在本机提取主体并清理边缘底色…'
      : mode === 'portrait' ? '正在本机识别人物和发丝，大图可能需要几分钟…'
      : mode === 'modnet' ? 'MODNet 正在提取人物…'
      : mode === 'vitmatte' ? 'ViTMatte-S 正在精修边缘，首次使用需要加载模型…'
      : guided ? '本机 CPU 正在识别主体，大图可能需要几分钟…' : '正在本机处理…'
    try {
      let parts
      if (mode === 'vitmatte') {
        if (!committed && sourceTransparent !== true) throw Error('请先抠出主体，或导入带透明背景的图。')
        const material = regions.filter(visibleRegion).map(r => ({...r, kind:'material'}))
        const header = {sourceBytes:file.size, baseBytes:committed?.blob.size ?? 0, regions:material}
        parts = [JSON.stringify(header), '\n', file]
        if (committed) parts.push(committed.blob)
      } else {
        const edits = mode === 'subject' || mode === 'modnet' ? [] : allowsRegions() && regions.length ? {strokes, regions} : strokes
        parts = [JSON.stringify(edits), '\n', file]
      }
      const body = new Blob(parts, {type:'application/octet-stream'})
      const path = mode === 'glow' ? (guided ? '/cutout/guided' : '/cutout') : '/cutout/' + mode
      const r = await workspaceFetch(path, {method:'POST', body})
      if (!r.ok) throw Error(await r.text())
      const info = r.headers.get('X-Cutout-Info')
      const title = ({subject:'通用主体抠图结果', portrait:portraitFamily + ' 主体抠图结果', auto:'自动精修结果', modnet:'MODNet 快速人像结果',
        vitmatte:'ViTMatte-S 精修后 · 待应用'})[mode] || '抠图结果'
      const record = await loadPngRecord(await r.blob(), title)
      if (mode === 'vitmatte') {
        el('tool').value = 'off'
        setMaterialActive(false)
        refinement = record
        comparingRefinement = false
        showPreview(record.image, true, title)
        el('status').textContent = ''
        syncRefineControls()
        return
      }
      sam.reset()
      await commitNewResult({...record, report:info && JSON.parse(info)})
      sam.sync()
      el('status').textContent = mode === 'subject' || mode === 'modnet' ? '已完成。可以下载透明 PNG。' : '已完成。可以下载透明 PNG，或在原图上标记需要修补的地方。'
    } catch (err) { el('status').textContent = err.message }
    finally { setSingleDisabled(false) }
  }
  el('example').onclick = () => {
    const demo = document.createElement('canvas')
    demo.width=720; demo.height=420
    const c = demo.getContext('2d')
    c.fillStyle='#080a11'; c.fillRect(0,0,720,420)
    for (let i=0;i<20;i++) {
      c.beginPath(); c.moveTo(90+i*5,90+i*3)
      c.bezierCurveTo(228,245-i*5,276,92+i*6,478,238)
      c.strokeStyle='rgba(40,164,255,'+(.025+i*.004)+')'; c.lineWidth=28-i; c.stroke()
    }
    for (let i=1;i<=24;i++) {
      c.fillStyle='rgba(124,214,255,'+(.10+(i%5)*.12)+')'
      c.beginPath(); c.arc(65+(i*31)%283,71+(i*23)%115,1+i%3,0,7); c.fill()
    }
    c.beginPath(); c.moveTo(346,173); c.lineTo(628,294); c.lineTo(380,268); c.lineTo(411,224); c.closePath()
    c.fillStyle='#173959'; c.fill(); c.strokeStyle='#60cdff'; c.lineWidth=5; c.stroke()
    c.beginPath(); c.moveTo(388,192); c.lineTo(583,278); c.lineTo(434,229); c.closePath()
    c.fillStyle='#030812'; c.fill()
    demo.toBlob(blob => choose(new File([blob],'光效示例.png',{type:'image/png'}), true))
  }
}
