import {workspaceFetch} from './workspaceFetch.js'

const wordType = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
const initialAngles = [-5, -4.5, -4, -3.5, -3, -2.5, -2, -1.5, -1, 1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5, 5]
const exportTypes = {jpg:'image/jpeg', docx:wordType, pdf:'application/pdf', png:'image/png', zip:'application/zip'}
const imageFormats = ['jpg', 'png']

function receivedSize(bytes) {
  return bytes < 1024 ? bytes + ' 字节' : (bytes / 1024).toLocaleString('zh-CN', {maximumFractionDigits:2}) + ' KB'
}

function randomAngle(...excluded) {
  const choices = initialAngles.filter(angle => !excluded.includes(angle))
  return choices[Math.floor(Math.random() * choices.length)]
}

async function checkedResponse(path, options) {
  const response = await workspaceFetch(path, options)
  if (!response.ok) {
    const detail = response.headers.get('Content-Type')?.includes('application/json')
      ? (await response.json()).error : await response.text()
    throw new Error(detail || '请求失败，请稍后重试。')
  }
  return response
}

function message(error) {
  return error instanceof TypeError ? '无法连接工作台，请检查网络后重试。' : error.message
}

export function createStampWorkspace(el, accountId, onArchived) {
  const company = el('stampCompany'), fileInput = el('stampFile')
  const preview = el('stampPreview'), render = el('stampRender'), empty = el('stampPreviewEmpty')
  const download = el('stampDownload'), status = el('stampStatus')
  const manual = el('stampManual'), angle = el('stampAngle')
  const format = el('stampFormat'), quality = el('stampQuality'), maxKb = el('stampMaxKb'), scope = el('stampLimitScope')
  const style = el('stampStyle'), uyghur = el('stampUyghur'), serial = el('stampSerial'), sample = el('stampStyleSample')
  const uyghurHint = el('stampUyghurHint'), regenerateUyghur = el('stampRegenerateUyghur')
  const font = el('stampFont'), effect = el('stampEffect'), zoom = el('stampZoom')
  const clock = company.ownerDocument.defaultView
  let file, previousInitialAngle, angleAdjusted = false, busy = false, composing = false
  let previewRequest, previewURL, previewBlob, documentURL, previewTimer
  let uyghurCompany = '', uyghurState = 'needed'
  let loadingStyles = false, stylesLoaded = false, hasFonts = false, hasEffects = false
  const placement = createPagePlacement(el, {
    changed(dirty = true) { if (dirty && manual.checked && !busy) clearResult(); sync() },
    locked:() => busy,
    draft:() => previewBlob && !composing && {company:company.value.trim(), appearance:styleFields(), styleLabel:styleLabel(), uyghurState,
      angle:Number(angle.value), angleAdjusted, blob:previewBlob},
    selected(mark) {
      if (mark) {
        company.value = mark.company
        style.value = mark.appearance.style
        font.value = mark.appearance.font || 'template'
        effect.value = mark.appearance.effect || 'template'
        uyghur.value = mark.appearance.uyghur || ''
        uyghurCompany = mark.company
        uyghurState = style.value === 'horgos' ? mark.uyghurState : 'needed'
        serial.value = mark.appearance.serial || ''
        if (previewBlob !== mark.blob) refreshDraft(null, mark.blob)
        angle.value = String(mark.angle)
        angleAdjusted = mark.angleAdjusted
        showAngle()
      }
    },
  })

  function styleFields() {
    const fields = {style:style.value || 'auto'}
    if (hasFonts) fields.font = font.value || 'template'
    if (hasEffects) fields.effect = effect.value || 'template'
    if (fields.style === 'horgos') fields.uyghur = uyghur.value.trim()
    if (['horgos', 'alternate'].includes(fields.style)) fields.serial = serial.value
    return fields
  }

  function styleLabel() {
    const labels = [style.selectedOptions[0]?.textContent || '通用圆章']
    if (font.value !== 'template' && font.selectedOptions.length) labels.push(font.selectedOptions[0].textContent)
    if (effect.value !== 'template' && effect.selectedOptions.length) labels.push(effect.selectedOptions[0].textContent)
    return labels.join(' · ')
  }

  function detailErrors() {
    const fields = styleFields()
    return [
      fields.uyghur && Array.from(fields.uyghur).length > 96 ? '维文公司名最多可填 96 个字符。' : '',
      fields.serial && !/^[0-9]{1,18}$/.test(fields.serial) ? '印章编号须为 1–18 位数字（0–9）。' : '',
    ]
  }

  function catalogOptions(items, required) {
    if (!Array.isArray(items) || !items.length) throw Error()
    const options = new Map()
    for (const item of items) {
      if (!item || typeof item.id !== 'string' || !item.id.trim() || typeof item.label !== 'string'
        || !item.label.trim() || options.has(item.id)) throw Error()
      const option = style.ownerDocument.createElement('option')
      option.value = item.id
      option.textContent = item.label
      options.set(item.id, option)
    }
    if (!options.has(required)) throw Error()
    return options
  }

  function fillOptions(select, options, fallback) {
    const previous = select.value
    select.replaceChildren(...options.values())
    select.value = options.has(previous) ? previous : fallback
  }

  async function loadStyles() {
    if (stylesLoaded || loadingStyles) return
    loadingStyles = true
    const notice = el('stampStyleStatus'), retry = el('stampRetryStyles')
    notice.textContent = '正在加载样式…'
    retry.hidden = true
    try {
      const response = await checkedResponse('/api/stamp/styles')
      const catalog = await response.json()
      const shapes = catalogOptions(catalog.styles, 'auto')
      const fonts = catalog.fonts === undefined ? null : catalogOptions(catalog.fonts, 'template')
      const effects = catalog.effects === undefined ? null : catalogOptions(catalog.effects, 'template')
      if (!shapes.has(catalog.default)) throw Error()
      fillOptions(style, shapes, catalog.default)
      if (fonts) fillOptions(font, fonts, 'template')
      if (effects) fillOptions(effect, effects, 'template')
      hasFonts = !!fonts
      hasEffects = !!effects
      stylesLoaded = true
      notice.textContent = ''
    } catch {
      notice.textContent = '样式列表加载失败，仍可使用通用圆章。'
      retry.hidden = false
    } finally {
      loadingStyles = false
      sync()
    }
  }

  function nameLength() {
    return Array.from(company.value.trim()).length
  }

  function validName() {
    const length = nameLength()
    return length >= 2 && length <= 48
  }

  function needsUyghur() {
    return style.value === 'horgos' && validName() && uyghurState === 'needed'
  }

  function sync() {
    const blocked = manual.checked && format.value === 'docx' ? placement.wordBlockedPages() : []
    const images = imageFormats.includes(format.value)
    const limit = maxKb.value.trim()
    const badLimit = !!limit && (!/^[0-9]+$/.test(limit) || Number(limit) < 1 || Number(limit) > 98304)
    const limitError = badLimit ? '大小上限须为 1–98304 之间的整数，留空表示不限。' : ''
    el('stampExportOptions').disabled = busy
    el('stampScopeRow').hidden = !images || !limit
    scope.disabled = busy || !images || !limit
    el('stampLimitLabel').textContent = images && scope.value === 'page' ? '每张上限（KB）' : '文件上限（KB）'
    const scopeHint = scope.value === 'file' ? '上限按最终下载的文件计算，包含多页 ZIP。' : '大小上限按每张图片计算，压缩包大小另计。'
    const formatHint = images ? '单页下载 ' + format.value.toUpperCase() + '，多页打包为 ZIP。' + scopeHint
      : '大小上限按整份 ' + (format.value === 'docx' ? 'Word' : 'PDF') + ' 文档计算。'
    el('stampFormatHint').textContent = formatHint + '1 KB = 1024 字节。'
    el('stampLimitError').textContent = limitError
    maxKb.setCustomValidity(limitError)
    maxKb.setAttribute('aria-invalid', String(badLimit))
    const [nameError, numberError] = detailErrors()
    uyghur.setCustomValidity(nameError)
    serial.setCustomValidity(numberError)
    uyghur.setAttribute('aria-invalid', String(!!nameError))
    serial.setAttribute('aria-invalid', String(!!numberError))
    el('stampDetailError').textContent = nameError || numberError
    const hasSerial = style.value === 'horgos' || style.value === 'alternate'
    el('stampDetails').hidden = !hasSerial
    el('stampDetails').disabled = busy || !hasSerial
    el('stampUyghurLabel').hidden = uyghur.hidden = uyghur.disabled = style.value !== 'horgos'
    el('stampUyghurTools').hidden = uyghur.hidden
    regenerateUyghur.disabled = busy || composing || !validName() || (needsUyghur() && !!previewRequest)
    const review = '盖章前请熟悉维文的人对照公司登记全称核对。'
    const draftHint = {
      needed: validName() ? '正在准备维文草稿…' : '输入中文公司全称后会自动生成维文草稿。',
      generated: '已生成草稿，字号可能是音译，可直接修改。' + review,
      failed: '维文草稿生成失败，可重新生成或手动填写。' + review,
      unsupported: '当前运行的工作台服务尚不支持自动生成维文。请重启工作台服务后点击“重新生成维文”，也可手动填写。' + review,
      entered: review,
    }[uyghurState]
    if (uyghurHint.textContent !== draftHint) uyghurHint.textContent = draftHint
    style.disabled = busy || !stylesLoaded
    font.disabled = busy || font.options.length < 2
    effect.disabled = busy || effect.options.length < 2
    font.title = font.selectedOptions[0]?.textContent || ''
    effect.title = effect.selectedOptions[0]?.textContent || ''
    el('stampWordWarning').hidden = !blocked.length
    if (blocked.length) el('stampWordWarning').textContent = '第 ' + blocked.join('、') + ' 页的印章无法写入 Word。可选 JPG、PDF 或 PNG，或删除这些页的印章后重新放置。'
    el('stampRun').disabled = busy || !file || blocked.length > 0 || badLimit || (manual.checked ? !placement.count() : composing || !validName() || needsUyghur() || !!(nameError || numberError))
    el('stampRun').textContent = manual.checked && placement.count()
      ? '生成盖章文件（' + placement.count() + ' 枚）' : '生成盖章文件'
    el('stampAdd').disabled = company.disabled = busy
    el('stampPlacement').disabled = angle.disabled = el('stampUpright').disabled = el('stampRandomAngle').disabled = el('stampPage').disabled = format.disabled = busy
    el('stampDeleteMark').disabled = busy || !placement.selection()
    el('stampNewMark').disabled = busy || !file || placement.count() >= 100
    el('stampMarkList').disabled = busy || !placement.count()
    render.disabled = !validName() || !!previewRequest || !!(nameError || numberError)
  }

  function clearResult() {
    if (documentURL) URL.revokeObjectURL(documentURL)
    documentURL = null
    download.hidden = true
    download.removeAttribute('href')
    status.textContent = ''
    status.dataset.error = 'false'
  }

  function refreshDraft(event, savedBlob) {
    const name = company.value.trim()
    if (!composing && !event?.isComposing && uyghurCompany !== name) {
      uyghurCompany = name
      uyghurState = 'needed'
      uyghur.value = ''
    }
    if (!savedBlob) clearResult()
    if (!savedBlob && manual.checked && placement.selection()) {
      placement.deselect()
      if (!angleAdjusted) chooseNewAngle()
    }
    clock.clearTimeout(previewTimer)
    previewRequest?.abort()
    previewRequest = null
    if (previewURL) URL.revokeObjectURL(previewURL)
    previewURL = null
    previewBlob = null
    if (zoom.open) zoom.close()
    el('stampDetailOpen').hidden = true
    preview.removeAttribute('src')
    sample.hidden = true
    sample.removeAttribute('src')
    preview.hidden = el('stampCaption').hidden = true
    empty.hidden = false
    render.hidden = true
    const length = nameLength()
    const invalid = length > 0 && !validName()
    const error = invalid ? '请输入 2–48 个字的公司全称。' : ''
    el('stampCount').textContent = length + ' / 48 字'
    el('stampCount').dataset.error = String(invalid)
    company.setCustomValidity(error)
    company.setAttribute('aria-invalid', String(invalid))
    const detailError = detailErrors().find(Boolean)
    empty.textContent = error || detailError || (length ? '正在准备印章预览…' : '输入公司全称后，印章预览会自动更新')
    sync()
    if (savedBlob) showPreview(company.value.trim(), savedBlob)
    else if (validName() && (!detailError || needsUyghur()) && !composing && !event?.isComposing) {
      previewTimer = clock.setTimeout(renderPreview, 400)
    }
  }

  function showPreview(name, blob) {
    previewBlob = blob
    preview.src = previewURL = URL.createObjectURL(blob)
    sample.src = previewURL
    el('stampDetailOpen').hidden = false
    sample.hidden = !manual.checked
    preview.alt = sample.alt = name + ' · ' + styleLabel()
    preview.hidden = el('stampCaption').hidden = false
    empty.hidden = render.hidden = true
    el('stampCaption').textContent = name + ' · ' + nameLength() + ' 字 · ' + styleLabel()
    if (style.value === 'horgos' && !uyghur.value.trim() && ['failed', 'unsupported'].includes(uyghurState)) {
      el('stampCaption').textContent += ' · 维文草稿未生成'
    }
  }

  async function fillUyghurDraft(name, signal) {
    try {
      const response = await workspaceFetch('/api/stamp/uyghur-draft?' + new URLSearchParams({company:name}),
        {method:'POST', signal})
      if (signal.aborted) return
      // Previous versions return an HTML 400 for an unknown POST route.
      const legacyRoute = response.status === 400 && response.headers.get('Content-Type')?.toLowerCase().startsWith('text/html')
      if ([404, 405].includes(response.status) || legacyRoute) {
        uyghurState = 'unsupported'
        sync()
        return
      }
      if (!response.ok) throw new Error()
      const {uyghur:text} = await response.json()
      if (signal.aborted) return
      if (typeof text !== 'string' || !text.trim()) throw new Error()
      uyghur.value = text
      uyghurState = 'generated'
    } catch {
      if (signal.aborted) return
      uyghurState = 'failed'
    }
    sync()
  }

  async function renderPreview() {
    const name = company.value.trim()
    if (!validName() || composing || previewRequest || previewURL) return
    clock.clearTimeout(previewTimer)
    const request = previewRequest = new AbortController()
    render.hidden = true
    sync()
    try {
      if (needsUyghur()) {
        await fillUyghurDraft(name, request.signal)
        if (request.signal.aborted) return
      }
      const error = detailErrors().find(Boolean)
      if (error) { empty.textContent = error; return }
      empty.textContent = '正在生成印章…'
      const response = await checkedResponse('/api/stamp/preview?' + new URLSearchParams({company:name, ...styleFields()}),
        {method:'POST', signal:request.signal})
      const blob = await response.blob()
      if (!blob.size || blob.type !== 'image/png') throw new Error('未收到印章图片。')
      if (request.signal.aborted) return
      showPreview(name, blob)
    } catch (error) {
      if (request.signal.aborted) return
      empty.textContent = message(error)
      el('stampCaption').textContent = message(error)
      el('stampCaption').hidden = !manual.checked
      render.hidden = false
    } finally {
      if (previewRequest === request) previewRequest = null
      sync()
    }
  }

  function addFiles(files) {
    if (!files?.length || busy) return
    clearResult()
    const candidate = files[0]
    const error = files.length !== 1 ? '每次请选择一份 Word 文档。'
      : !/\.docx$/i.test(candidate.name) ? '请选择 .docx 文档。旧版 .doc 文件可以在 Word 中另存为 .docx。'
      : !candidate.size ? '这份文档为空，请重新选择。'
      : candidate.size > 32 * 1024 * 1024 ? '文档超过 32 MB，请选择较小的文件。' : ''
    file = error ? null : candidate
    placement.setFile(file)
    if (file) {
      previousInitialAngle = randomAngle(previousInitialAngle, Number(angle.value))
      angleAdjusted = false
      angle.value = String(previousInitialAngle)
      showAngle()
    }
    el('stampFileName').textContent = file ? file.name : '选择或拖入 Word 文档'
    el('stampFileInfo').textContent = file
      ? (file.size / 1024 / 1024).toFixed(2) + ' MB · 点击更换文档' : '.docx · 最大 32 MB'
    status.textContent = error
    status.dataset.error = String(!!error)
    sync()
  }

  async function stampDocument(event) {
    event.preventDefault()
    const name = company.value.trim()
    const stamps = manual.checked ? placement.exportStamps() : null
    if (el('stampRun').disabled) return
    clearResult()
    busy = true
    const kind = format.value
    status.textContent = stamps ? '正在生成含 ' + stamps.length + ' 枚印章的文件…' : '正在查找落款并盖章…'
    sync()
    try {
      const query = new URLSearchParams({name:file.name, format:kind, quality:quality.value})
      if (maxKb.value.trim()) {
        query.set('max_kb', String(Number(maxKb.value)))
        if (imageFormats.includes(kind)) query.set('limit_scope', scope.value)
      }
      let body = file, type = wordType
      if (stamps) {
        type = 'application/octet-stream'
        body = new Blob([JSON.stringify({stamps}), '\n', file], {type})
      } else {
        query.set('company', name)
        query.set('angle', angle.value)
        for (const [field, value] of Object.entries(styleFields())) query.set(field, value)
      }
      const response = await checkedResponse('/api/stamp/document?' + query, {
        method:'POST', headers:{'Content-Type':type, 'X-Account-Id':String(accountId)}, body,
      })
      const blob = await response.blob()
      const extension = imageFormats.includes(kind) && blob.type === exportTypes.zip ? 'zip' : kind
      if (!blob.size || blob.type !== exportTypes[extension]) throw new Error('未收到所选格式的文件，请重试。')
      const perImageZip = extension === 'zip' && query.get('limit_scope') === 'page'
      if (query.has('max_kb') && !perImageZip && blob.size > Number(query.get('max_kb')) * 1024) {
        throw new Error('生成的文件超过 ' + query.get('max_kb') + ' KB 上限，请调整上限后重试。')
      }
      download.href = documentURL = URL.createObjectURL(blob)
      download.download = file.name.replace(/\.docx$/i, '') + '-已盖章.' + extension
      const fileLabel = {jpg:'JPG', docx:'Word', pdf:'PDF', png:'PNG'}[kind]
      download.querySelector('span').textContent = extension === 'zip' ? '下载全部页面 ' + fileLabel + '（ZIP）' : '下载已盖章的 ' + fileLabel
      download.hidden = false
      status.textContent = extension === 'zip'
        ? '全部页面已打包。ZIP 共 ' + receivedSize(blob.size) + '。' + (perImageZip ? '每张图片均在 ' + query.get('max_kb') + ' KB 以内。' : '')
        : '盖章完成，' + fileLabel + ' 文件大小为 ' + receivedSize(blob.size) + '。'
      status.textContent += '已保存到盖章历史。'
      onArchived?.()
    } catch (error) {
      const detail = message(error)
      if (!stamps && /(找不到|未找到).*(公司全称|公司名称)/.test(detail)) {
        manual.checked = true
        changePlacement()
        el('stampPlacementHint').textContent = '文档中未找到该公司全称，已切换到手动定位。请在页面上点击盖章位置。'
      } else {
        status.dataset.error = 'true'
        status.textContent = detail
      }
    } finally {
      busy = false
      sync()
    }
  }

  function showAngle() {
    el('stampAngleValue').value = angle.value + '°'
    preview.style.transform = 'rotate(' + angle.value + 'deg)'
  }

  function chooseNewAngle() {
    angle.value = String(randomAngle(Number(angle.value)))
    angleAdjusted = false
    showAngle()
  }

  function changePlacement() {
    clearResult()
    el('stampSealStage').hidden = manual.checked
    sample.hidden = !manual.checked || !previewBlob
    el('stampDocumentStage').hidden = !manual.checked
    el('stampMarks').hidden = !manual.checked
    el('stampForm').noValidate = manual.checked
    el('stampPreviewTitle').textContent = manual.checked ? '页面定位' : '印章预览'
    el('stampPlacementHint').textContent = manual.checked ? '点击页面空白处新增一枚，翻页可继续盖章。更换公司或外观设置后，可再放置不同的章。'
      : '优先匹配“盖章”“签章”或“公章”附近的公司全称，其次取最后一次出现的位置。'
    el('stampCaption').hidden = !previewURL && (!manual.checked || render.hidden)
    placement.show(manual.checked)
    sync()
  }

  el('stampAdd').onclick = () => fileInput.click()
  fileInput.onchange = () => { addFiles(fileInput.files); fileInput.value = '' }
  for (const input of [company, uyghur, serial]) {
    input.oninput = event => {
      if (input === uyghur) uyghurState = 'entered'
      refreshDraft(event)
    }
    input.addEventListener('compositionstart', () => { composing = true; refreshDraft() })
    input.addEventListener('compositionend', () => { composing = false; refreshDraft() })
  }
  regenerateUyghur.onclick = () => {
    uyghurState = 'needed'
    refreshDraft()
    return renderPreview()
  }
  for (const select of [style, font, effect]) select.onchange = () => { refreshDraft(); return renderPreview() }
  el('stampRetryStyles').onclick = loadStyles
  el('stampDetailOpen').onclick = () => {
    if (!previewURL || zoom.open) return
    el('stampZoomImage').src = previewURL
    el('stampZoomCaption').textContent = el('stampCaption').textContent
    zoom.showModal()
  }
  zoom.addEventListener('close', () => el('stampZoomImage').removeAttribute('src'))
  render.onclick = renderPreview
  el('stampManual').onchange = el('stampAuto').onchange = changePlacement
  angle.oninput = () => { angleAdjusted = true; clearResult(); showAngle(); if (manual.checked) placement.setAngle(Number(angle.value), true) }
  el('stampRandomAngle').onclick = () => {
    chooseNewAngle()
    clearResult()
    if (manual.checked) placement.setAngle(Number(angle.value), false)
  }
  format.onchange = () => {
    clearResult()
    placement.formatChanged()
    sync()
  }
  quality.onchange = scope.onchange = maxKb.oninput = () => { clearResult(); sync() }
  el('stampNewMark').onclick = () => {
    if (busy || placement.count() >= 100) return
    placement.newMark()
    if (!angleAdjusted) chooseNewAngle()
    clearResult()
    sync()
  }
  el('stampUpright').onclick = () => { angle.value = '0'; angle.oninput() }
  el('stampForm').onsubmit = stampDocument
  sync()
  void loadStyles()
  return {addFiles}
}

function createPagePlacement(el, {changed, locked, draft, selected}) {
  const picker = el('stampPage'), paper = el('stampPaper'), sheet = el('stampPageImage')
  const list = el('stampMarkList'), notice = el('stampPageNotice'), retry = el('stampRetryPages')
  const marks = new Map()
  let file, pages = [], index = 0, active, drag, request, visible = false, ready = false, nextId = 1, adding = false
  let lastPlacedAngle

  function select(mark) {
    if (active) active.node.dataset.selected = 'false'
    active = mark
    adding = false
    list.value = mark?.id || ''
    if (mark) {
      mark.node.dataset.selected = 'true'
      selected(mark)
    }
    changed(false)
  }

  function updateCount() { el('stampMarkCount').textContent = '已放置 ' + marks.size + ' 枚' }

  function removeSelected() {
    if (!active || locked()) return
    const mark = active
    select(null)
    marks.delete(mark.id)
    URL.revokeObjectURL(mark.url)
    mark.node.remove()
    mark.option.remove()
    updateCount()
    notice.textContent = '已删除选中印章'
    changed()
  }

  function position(mark, x, y) {
    const clamp = value => Math.max(0, Math.min(1, value))
    mark.x = clamp(x)
    mark.y = clamp(y)
    mark.node.style.left = (mark.x * 100) + '%'
    mark.node.style.top = (mark.y * 100) + '%'
    changed()
  }

  function addMark(x, y) {
    const source = draft()
    if (!source) { notice.textContent = '请输入公司全称，待印章预览生成后再放置。'; return }
    if (marks.size >= 100) { notice.textContent = '一份文档最多放置 100 枚印章。'; return }
    const doc = paper.ownerDocument, id = String(nextId++)
    const node = doc.createElement('span'), image = doc.createElement('img'), option = doc.createElement('option')
    const mark = {...source, id, page:index + 1, wordAnchor:pages[index].canPlace !== false,
      node, image, option, url:URL.createObjectURL(source.blob)}
    if (!source.angleAdjusted && (active || source.angle === lastPlacedAngle)) mark.angle = randomAngle(source.angle, lastPlacedAngle)
    lastPlacedAngle = mark.angle
    node.className = 'stamp-mark'
    node.dataset.id = id
    node.style.width = (40 / pages[index].widthMm * 100) + '%'
    image.src = mark.url
    image.alt = source.company + ' · ' + source.styleLabel
    image.draggable = false
    image.style.transform = 'rotate(' + mark.angle + 'deg)'
    node.append(image)
    el('stampPageMarks').append(node)
    option.value = id
    option.textContent = '#' + id + ' · 第 ' + mark.page + ' 页 · ' + source.company + ' · ' + source.styleLabel
    list.append(option)
    marks.set(id, mark)
    select(mark)
    position(mark, x, y)
    updateCount()
    notice.textContent = '点击空白处继续盖章，拖动已选印章可调整位置。'
    return mark
  }

  function canPlace() { return pages[index] && (pages[index].canPlace !== false || el('stampFormat').value !== 'docx') }

  function showPageNotice() {
    if (!ready) return
    paper.setAttribute('aria-disabled', String(!canPlace()))
    notice.textContent = canPlace() ? '点击空白处新增印章，点击已有印章可选中并拖动。'
      : '此页无法定位 Word 印章。可切换为 JPG、PDF 或 PNG 在此页盖章，或选择其他页。'
  }

  function displayPage() {
    const page = pages[index]
    drag = null
    ready = false
    for (const mark of marks.values()) mark.node.hidden = mark.page !== index + 1
    paper.hidden = false
    paper.style.aspectRatio = page.widthMm + ' / ' + page.heightMm
    sheet.alt = '文档第 ' + (index + 1) + ' 页'
    notice.textContent = '正在显示第 ' + (index + 1) + ' 页…'
    sheet.onload = () => {
      if (pages[index] !== page) return
      ready = true
      showPageNotice()
      changed(false)
    }
    sheet.onerror = () => {
      if (pages[index] !== page) return
      ready = false
      drag = null
      paper.hidden = true
      retry.hidden = false
      notice.textContent = '此页预览加载失败，请重试。'
      changed(false)
    }
    sheet.src = page.image
    changed(false)
  }

  async function loadPages() {
    if (!file || !visible || request) return
    const job = request = new AbortController()
    pages = []
    ready = false
    drag = null
    paper.hidden = retry.hidden = el('stampPagePicker').hidden = true
    notice.textContent = '正在排版 Word 文档并读取页面…'
    changed(false)
    try {
      const response = await checkedResponse('/api/stamp/pages', {method:'POST', headers:{'Content-Type':wordType}, body:file, signal:job.signal})
      const result = await response.json()
      if (job.signal.aborted) return
      if (!Array.isArray(result.pages) || !result.pages.length || result.pages.some(page =>
        !(Number.isFinite(page.widthMm) && page.widthMm > 0 && Number.isFinite(page.heightMm) && page.heightMm > 0)
        || !page.image?.startsWith('data:image/png;base64,'))) throw Error('未能读取 Word 的页面预览。')
      pages = result.pages
      index = Math.min(index, pages.length - 1)
      if (active && active.page !== index + 1) select(null)
      picker.replaceChildren(...pages.map((page, i) => {
        const option = picker.ownerDocument.createElement('option')
        option.value = String(i)
        option.textContent = '第 ' + (i + 1) + ' 页' + (page.canPlace === false ? '（仅图片 / PDF）' : '')
        return option
      }))
      picker.value = String(index)
      el('stampPagePicker').hidden = !visible || pages.length < 2
      displayPage()
    } catch (error) {
      if (job.signal.aborted) return
      retry.hidden = false
      notice.textContent = message(error)
    } finally {
      if (request === job) request = null
    }
  }

  function atPointer(event) {
    const bounds = paper.getBoundingClientRect()
    return {x:(event.clientX - bounds.left) / bounds.width, y:(event.clientY - bounds.top) / bounds.height}
  }

  paper.onpointerdown = event => {
    if (!ready || locked() || !canPlace() || event.button !== 0 || drag) return
    const start = atPointer(event)
    let mark = !adding && marks.get(event.target.closest('.stamp-mark')?.dataset.id)
    if (event.pointerType === 'touch' && !mark) {
      drag = {id:event.pointerId, tap:true, clientX:event.clientX, clientY:event.clientY}
      return
    }
    if (mark) { select(mark); notice.textContent = '已选中 ' + mark.company + '，可移动、调角度或删除。' }
    else mark = addMark(start.x, start.y)
    if (!mark) return
    drag = {id:event.pointerId, mark, dx:mark.x - start.x, dy:mark.y - start.y}
    paper.setPointerCapture?.(event.pointerId)
  }
  paper.onpointermove = event => {
    if (!drag?.mark || event.pointerId !== drag.id || locked()) return
    const current = atPointer(event)
    position(drag.mark, current.x + drag.dx, current.y + drag.dy)
  }
  paper.onpointerup = event => {
    if (!drag || event.pointerId !== drag.id) return
    if (drag.tap && !locked() && Math.hypot(event.clientX - drag.clientX, event.clientY - drag.clientY) < 8) {
      const tap = atPointer(event)
      addMark(tap.x, tap.y)
    }
    drag = null
  }
  paper.onlostpointercapture = paper.onpointercancel = event => {
    if (event.pointerId === drag?.id) drag = null
  }
  paper.onkeydown = event => {
    if (!ready || locked() || !canPlace()) return
    const step = event.shiftKey ? 5 : 1
    const dx = step / pages[index].widthMm, dy = step / pages[index].heightMm
    const moves = {ArrowLeft:[-dx, 0], ArrowRight:[dx, 0], ArrowUp:[0, -dy], ArrowDown:[0, dy]}
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); addMark(.5, .5); return }
    if (event.key === 'Delete') { event.preventDefault(); removeSelected(); return }
    if (!active || !Object.hasOwn(moves, event.key)) return
    event.preventDefault()
    const [horizontal, vertical] = moves[event.key]
    position(active, active.x + horizontal, active.y + vertical)
  }
  picker.onchange = () => {
    index = Number(picker.value)
    select(null)
    displayPage()
  }
  list.onchange = () => {
    const mark = marks.get(list.value)
    if (mark && mark.page !== index + 1) {
      index = mark.page - 1
      picker.value = String(index)
      displayPage()
    }
    select(mark)
  }
  el('stampDeleteMark').onclick = removeSelected
  retry.onclick = loadPages

  return {
    count:() => marks.size,
    wordBlockedPages() {
      const blocked = [...marks.values()].filter(mark => !mark.wordAnchor).map(mark => mark.page)
      return [...new Set(blocked)].sort((a, b) => a - b)
    },
    formatChanged:showPageNotice,
    selection:() => active,
    deselect:() => select(null),
    newMark() {
      select(null)
      adding = true
      notice.textContent = '点击本页准备盖章的位置。'
    },
    setAngle(value, adjusted) {
      if (!active) return
      active.angle = value
      active.angleAdjusted = adjusted
      active.image.style.transform = 'rotate(' + value + 'deg)'
    },
    exportStamps() {
      return [...marks.values()].map(({page, x, y, company, angle, appearance}) => ({page, x, y, company, angle, ...appearance}))
    },
    setFile(next) {
      request?.abort()
      request = null
      sheet.onload = sheet.onerror = null
      sheet.removeAttribute('src')
      file = next
      index = 0
      pages = []
      ready = false
      for (const mark of marks.values()) { URL.revokeObjectURL(mark.url); mark.option.remove() }
      el('stampPageMarks').replaceChildren()
      marks.clear()
      active = drag = null
      lastPlacedAngle = undefined
      adding = false
      nextId = 1
      updateCount()
      paper.hidden = retry.hidden = el('stampPagePicker').hidden = true
      notice.textContent = '导入 Word 文档后可选择盖章位置'
      void loadPages()
    },
    show(active) {
      visible = active
      if (!active) select(null)
      el('stampPagePicker').hidden = !active || pages.length < 2
      if (!active && request) { request.abort(); request = null }
      if (active && !pages.length) void loadPages()
    },
  }
}
