import {workspaceFetch} from './workspaceFetch.js'

const modelLabels = {fast:'轻量快速', quality:'精细'}
const stageLabels = {preparing:'准备模型', inference:'模型推理', encoding:'生成 PNG', receiving:'接收 PNG'}

function formatTime(seconds) {
  const minutes = Math.floor(seconds / 60)
  return (minutes ? minutes + ' 分 ' : '') + (seconds % 60) + ' 秒'
}

export function createUpscaleWorkspace(el, buildBatchZip, saveHistory) {
  const list = el('upscaleList'), doc = list.ownerDocument, scale = el('upscaleScale')
  const model = el('upscaleModel'), clock = doc.defaultView
  const input = el('upscaleInput'), preview = el('upscalePreview')
  const original = el('upscalePreviewOriginal'), result = el('upscalePreviewResult')
  const items = []
  let available = false, maxPixels = 36_000_000, maxSourcePixels = 24_000_000, selected = null, showResult = false
  let running = false, pauseRequested = false, packing = false, message = ''
  let reading = Promise.resolve()
  let canPoll = false

  function trackTime(job) {
    const started = clock.performance.now()
    const controller = new AbortController()
    let progress = null, observedAt = 0, fetching = false
    const elapsed = () => (clock.performance.now() - started) / 1000
    function draw() {
      const now = elapsed(), stage = progress?.stage
      const tiles = stage === 'inference' && progress.total > 0
        ? ' · ' + progress.completed + '/' + progress.total + ' 块' : ''
      el('upscaleStage').textContent = stage === 'queued' ? '等待处理 · 队列第 ' + progress.position + ' 位'
        : (stageLabels[stage] || '处理中') + tiles
      el('upscaleElapsed').textContent = '已用 ' + formatTime(Math.floor(now))
      const remaining = progress?.remaining_seconds
      const seconds = Number.isFinite(remaining) ? Math.ceil(remaining - (now - observedAt)) : 0
      let estimate = canPoll ? '正在估算剩余时间…' : '此版本服务仅提供用时'
      if (stage === 'queued') estimate = '开始推理后估算剩余时间'
      else if (stage === 'encoding' || stage === 'receiving') estimate = '模型推理已完成'
      else if (seconds > 0) estimate = '预计剩余 ' + formatTime(seconds)
      el('upscaleRemaining').textContent = estimate
    }
    async function poll() {
      if (fetching) return
      fetching = true
      try {
        const response = await workspaceFetch('/upscale/progress/' + job, {cache:'no-store', signal:controller.signal})
        if (!response.ok) return
        const sample = await response.json()
        if (controller.signal.aborted) return
        progress = sample
        observedAt = elapsed()
        draw()
      } catch {
        // Progress is optional. A missed sample leaves the image request and clock running.
      } finally {
        fetching = false
      }
    }
    el('upscaleTiming').hidden = false
    draw()
    const timer = clock.setInterval(() => { draw(); if (canPoll && !controller.signal.aborted) void poll() }, 1000)
    return {
      receive() {
        controller.abort()
        progress = {stage:'receiving'}
        draw()
      },
      stop() {
        clock.clearInterval(timer)
        controller.abort()
        el('upscaleTiming').hidden = true
        return elapsed()
      },
    }
  }

  function factor(item) {
    return item.factor || Number(scale.value)
  }

  function stateOf(item) {
    if (['pending', 'failed'].includes(item.state) &&
        (item.width * item.height > maxSourcePixels || item.width * item.height * factor(item) ** 2 > maxPixels)) {
      return 'limited'
    }
    return item.state
  }

  function syncPreview() {
    const completed = !!selected?.resultURL
    const showOutput = completed && showResult
    const url = selected?.width && (showOutput ? selected.resultURL : selected.sourceURL)
    preview.hidden = !url
    el('upscalePreviewEmpty').hidden = !!url
    if (url && preview.getAttribute('src') !== url) preview.src = url
    if (!url) preview.removeAttribute('src')
    const factorShown = showOutput ? selected.factor : 1
    const caption = url ? (showOutput ? modelLabels[selected.model] + ' · ' + factorShown + '× 放大结果' : '原图') + ' · ' +
      selected.width * factorShown + ' × ' + selected.height * factorShown + ' px' : ''
    el('upscalePreviewCaption').textContent = caption
    preview.alt = url ? selected.file.name + ' · ' + caption : ''
    original.disabled = !url
    result.disabled = !completed
    original.setAttribute('aria-pressed', String(!!url && !showOutput))
    result.setAttribute('aria-pressed', String(showOutput))
  }

  function sync() {
    const counts = {pending:0, failed:0, done:0, invalid:0, limited:0, reading:0, running:0}
    for (const item of items) {
      const state = stateOf(item), n = factor(item)
      counts[state]++
      item.row.dataset.state = state
      item.row.dataset.selected = item === selected ? 'true' : 'false'
      item.select.setAttribute('aria-pressed', String(item === selected))
      const dimensions = item.width ? item.width + ' × ' + item.height + ' → ' + item.width*n + ' × ' + item.height*n + ' px · ' : ''
      const modelName = modelLabels[item.model || model.value]
      const labels = {reading:'正在读取尺寸…', pending:'待处理 · ' + modelName, running:'正在放大 · ' + modelName,
        done:'已完成 · ' + modelName + ' ' + n + '× · 用时 ' + item.duration +
          (item.historyFailed ? ' · 未存入历史，请下载留存' : ''),
        failed:item.error, invalid:item.error, limited:item.width * item.height > maxSourcePixels
          ? '原图超过 ' + maxSourcePixels.toLocaleString() + ' 像素，请缩小原图'
          : '输出超过 ' + maxPixels / 10000 + ' 万像素，请降低倍率或缩小原图'}
      item.status.textContent = dimensions + labels[state]
      item.remove.disabled = running || packing
    }
    el('upscaleSummary').textContent = items.length
      ? '共 ' + items.length + ' 张 · 待处理 ' + counts.pending + ' · 已完成 ' + counts.done +
        (counts.failed ? ' · 失败 ' + counts.failed : '') +
        (counts.invalid + counts.limited ? ' · 不可处理 ' + (counts.invalid + counts.limited) : '')
      : '尚未添加图片'
    const busy = running || packing
    el('upscaleRun').disabled = busy || !available || !counts.pending || !!counts.reading
    el('upscaleRun').hidden = running
    el('upscalePause').hidden = !running
    el('upscalePause').disabled = pauseRequested
    el('upscaleRetry').hidden = !counts.failed
    el('upscaleRetry').disabled = busy || !available
    el('upscaleClear').disabled = busy || !items.length
    el('upscaleZip').disabled = busy || !counts.done
    const zipCaption = el('upscaleZip').querySelector('span')
    zipCaption.textContent = packing ? '正在打包…' : '下载 ZIP' + (counts.done ? '（' + counts.done + ' 张）' : '')
    el('upscaleNotice').textContent = available ? message : '尚未加载放大模型。请运行 python scripts/download_upscale_model.py --model all，然后重启服务。'
    syncPreview()
  }

  function remove(item) {
    if (item.sourceURL) URL.revokeObjectURL(item.sourceURL)
    if (item.resultURL) URL.revokeObjectURL(item.resultURL)
    const index = items.indexOf(item)
    items.splice(index, 1)
    item.row.remove()
    if (selected === item) {
      selected = items[index] || items.at(-1) || null
      showResult = !!selected?.resultURL
    }
  }

  async function readSize(item) {
    if (!items.includes(item)) return
    const image = new Image()
    try {
      image.src = item.sourceURL
      await image.decode()
      if (!items.includes(item)) return
      if (!image.naturalWidth || !image.naturalHeight) throw Error()
      if (Math.max(image.naturalWidth, image.naturalHeight) > 8192) {
        item.error = '图片单边不能超过 8192 像素'
      } else {
        item.width = image.naturalWidth
        item.height = image.naturalHeight
        item.state = 'pending'
      }
    } catch {
      if (!items.includes(item)) return
      item.error = '无法读取图片，请选择有效的 PNG、JPEG 或 WebP'
    }
    if (item.error) {
      item.state = 'invalid'
      URL.revokeObjectURL(item.sourceURL)
      item.sourceURL = ''
    }
    sync()
  }

  function addFiles(files) {
    if (!files?.length) return reading
    message = ''
    for (const file of files) {
      const supported = file.type ? ['image/png','image/jpeg','image/webp'].includes(file.type.toLowerCase())
        : /\.(png|jpe?g|webp)$/i.test(file.name)
      const error = !supported ? '仅支持 PNG、JPEG 和 WebP' : !file.size ? '文件为空'
        : file.size > 32 * 1024 * 1024 ? '图片超过 32 MB' : ''
      const row = doc.createElement('li'), select = doc.createElement('button'), status = doc.createElement('small')
      const name = doc.createElement('strong'), save = doc.createElement('a'), discard = doc.createElement('button')
      select.type = discard.type = 'button'
      select.className = 'upscale-select'
      name.textContent = name.title = file.name
      select.append(name, status)
      save.className = 'button upscale-download'
      save.textContent = '下载 PNG'
      save.hidden = true
      discard.className = 'upscale-remove'
      discard.textContent = '移除'
      discard.setAttribute('aria-label', '移除 ' + file.name)
      const item = {file, row, select, status, save, remove:discard, error, state:error ? 'invalid' : 'reading',
        width:0, height:0, factor:0, sourceURL:error ? '' : URL.createObjectURL(file), resultURL:''}
      select.onclick = () => { selected = item; showResult = !!item.resultURL; sync() }
      discard.onclick = () => { if (!running && !packing) { remove(item); message = ''; sync() } }
      row.append(select, save, discard)
      list.append(row)
      items.push(item)
      selected ??= item
      if (!error) reading = reading.then(() => readSize(item))
    }
    sync()
    return reading
  }

  async function processQueue(state) {
    if (running || packing || !available) return
    const queue = items.filter(item => stateOf(item) === state)
    if (!queue.length) return
    running = true
    pauseRequested = false
    message = ''
    try {
      for (const item of queue) {
        if (pauseRequested) break
        if (stateOf(item) !== state) continue
        item.factor = Number(scale.value)
        item.model = model.value
        item.state = 'running'
        message = '正在处理 ' + item.file.name
        sync()
        const token = Array.from(clock.crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
        const timer = trackTime(token)
        try {
          const response = await workspaceFetch('/upscale/' + item.factor, {
            method:'POST', headers:{'Content-Type':'application/octet-stream',
              'X-Upscale-Model':item.model, 'X-Upscale-Job':token}, body:item.file,
          })
          if (response.status === 429 || (response.status === 503 && response.headers.has('Retry-After'))) {
            item.state = 'pending'
            message = (await response.text() || '本机处理队列已满') + '。队列已暂停，可稍后继续。'
            break
          }
          if (!response.ok) throw Error(await response.text() || '放大失败，请重试。')
          timer.receive()
          const blob = await response.blob()
          if (!blob.size || blob.type !== 'image/png') throw Error('未收到 PNG 结果，请重试。')
          item.resultURL = URL.createObjectURL(blob)
          item.blob = blob
          item.save.href = item.resultURL
          item.save.download = (item.file.name.replace(/\.[^.]+$/, '') || '图片') + '-' + item.factor + 'x.png'
          item.save.hidden = false
          item.state = 'done'
          if (selected === item) showResult = true
        } catch (error) {
          item.error = error instanceof TypeError ? '无法连接本机服务，请重试。' : error.message
          item.state = 'failed'
        } finally {
          const seconds = timer.stop()
          if (item.state === 'done') item.duration = seconds < 0.1 ? '不足 0.1 秒' : (seconds < 60 ? seconds.toFixed(1) + ' 秒' : formatTime(Math.round(seconds)))
          else { item.factor = 0; item.model = null }
        }
        if (item.state === 'done' && saveHistory) {
          message = '正在保存历史记录 · ' + item.file.name
          sync()
          try {
            const saved = await saveHistory({
              kind:'upscale', name:item.file.name, model:item.model, scale:item.factor,
              width:item.width, height:item.height, outputWidth:item.width * item.factor,
              outputHeight:item.height * item.factor, duration:item.duration,
              downloadName:item.save.download, blob:item.blob,
            })
            item.historyFailed = saved === false
          } catch {
            item.historyFailed = true
          }
        }
        message = pauseRequested ? '队列已暂停' : ''
      }
    } finally {
      running = pauseRequested = false
      sync()
    }
  }

  async function downloadZip() {
    if (running || packing) return
    const entries = items.filter(item => item.blob).map(item => ({name:item.save.download, blob:item.blob}))
    if (!entries.length) return
    packing = true
    message = ''
    sync()
    try {
      const archive = await buildBatchZip(entries)
      const link = doc.createElement('a')
      link.href = URL.createObjectURL(archive)
      link.download = '高清放大.zip'
      doc.body.append(link)
      link.click()
      link.remove()
      doc.defaultView.setTimeout(() => URL.revokeObjectURL(link.href), 60_000)
    } catch (error) {
      message = '打包失败：' + error.message
    } finally {
      packing = false
      sync()
    }
  }

  original.onclick = () => { showResult = false; syncPreview() }
  result.onclick = () => { showResult = true; syncPreview() }
  el('upscaleAdd').onclick = () => input.click()
  input.onchange = () => { addFiles(input.files); input.value = '' }
  scale.onchange = sync
  model.onchange = sync
  el('upscaleRun').onclick = () => processQueue('pending')
  el('upscaleRetry').onclick = () => processQueue('failed')
  el('upscalePause').onclick = () => { pauseRequested = true; message = '当前图片完成后暂停'; sync() }
  el('upscaleZip').onclick = downloadZip
  el('upscaleClear').onclick = () => {
    if (running || packing) return
    while (items.length) remove(items[items.length - 1])
    message = ''
    sync()
  }
  sync()
  return {
    configure(config) {
      const models = config.upscale_models || {quality:config.upscale}
      canPoll = !!config.upscale_progress
      available = !!(models.fast || models.quality)
      for (const option of model.options) {
        option.disabled = !models[option.value]
        option.textContent = modelLabels[option.value] + (option.value === 'fast' ? ' · General x4v3' : ' · x4plus') +
          (option.disabled ? '（未安装）' : '')
      }
      model.disabled = !available
      model.value = models.fast ? 'fast' : 'quality'
      el('upscaleAdd').disabled = input.disabled = false
      if (config.upscale_max_pixels > 0) maxPixels = config.upscale_max_pixels
      if (config.max_source_pixels > 0) maxSourcePixels = config.max_source_pixels
      el('upscalePixelLimit').textContent = (maxPixels / 10000) + ' 万'
      sync()
    },
    addFiles,
  }
}
