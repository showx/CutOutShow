import {workspaceFetch} from './workspaceFetch.js'
import {cutoutExportColor, downloadCutout, resetCutoutExport} from './cutoutExport.js'

async function historyRequest(owner, path, options) {
  const response = await workspaceFetch(path, {cache:'no-store', ...options, headers:{'X-Account-Id':String(owner)}})
  if (!response.ok) {
    const error = new Error('历史记录服务返回 ' + response.status)
    error.status = response.status
    throw error
  }
  return response
}

async function saveRecord(owner, metadata, png) {
  const body = new Blob([JSON.stringify(metadata), '\n', png], {type:'application/octet-stream'})
  const response = await historyRequest(owner, '/history', {method:'POST', body})
  const record = await response.json()
  if (!Number.isSafeInteger(record?.id) || record.id <= 0) throw new Error('未收到历史记录保存确认')
  return record
}

export function createCutoutHistory(user) {
  if (!Number.isSafeInteger(user?.id) || user.id <= 0) throw new Error('请先登录账号')
  const owner = user.id
  return {
    save({blob, ...metadata}) {
      return saveRecord(owner, {...metadata, requestId:globalThis.crypto?.randomUUID?.()}, blob)
    },
    async list(page = 1, kind = 'all') {
      const query = new URLSearchParams({page, kind})
      return (await historyRequest(owner, '/history?' + query)).json()
    },
    async getBlob(id, kind) {
      const path = '/history/' + id + (kind === 'stamp' ? '/file' : '/image')
      return (await historyRequest(owner, path)).blob()
    },
    remove(id) { return historyRequest(owner, '/history/' + id, {method:'DELETE'}) },
  }
}

export function createHistoryView(el, cutoutHistory, user) {
  const document = el('historyWorkspace').ownerDocument
  const allAccounts = user.role === 'admin'
  el('historyScope').textContent = (allAccounts ? '全部账号' : '当前账号') + '的处理结果，按完成时间排列。'
  let historyRevision = 0, historyPreviewURL, selectedHistoryId
  let currentPage = 1
  const historyDate = new Intl.DateTimeFormat('zh-CN', {year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit'})
  function clearHistoryPreview() {
    el('historyDownload').hidden = true
    el('historyDownload').onclick = null
    el('historyDownload').removeAttribute('href')
    el('historyExportOptions').hidden = true
    el('historyImage').hidden = true
    el('historyImage').removeAttribute('src')
    if (historyPreviewURL) URL.revokeObjectURL(historyPreviewURL)
    historyPreviewURL = undefined
  }
  async function previewHistory(entry, button) {
    const token = ++historyRevision
    if (selectedHistoryId !== entry.id) resetCutoutExport(el, 'history')
    selectedHistoryId = entry.id
    const list = el('historyList')
    list.querySelector('[aria-current]')?.removeAttribute('aria-current')
    button.setAttribute('aria-current', 'true')
    clearHistoryPreview()
    el('historyName').textContent = entry.name
    el('historyInfo').textContent = entry.kind === 'upscale'
      ? entry.width + ' × ' + entry.height + ' → ' + entry.outputWidth + ' × ' + entry.outputHeight + ' px · 用时 ' + entry.duration
      : entry.kind === 'stamp' ? [entry.company, entry.mode, entry.stampCount + ' 枚印章'].join(' · ') : ''
    el('historyPreviewStatus').textContent = '正在读取结果…'
    const remove = el('historyDelete')
    remove.hidden = entry.ownerId !== user.id
    remove.disabled = remove.hidden
    remove.onclick = remove.hidden ? null : async () => {
      if (!confirm('删除“' + entry.name + '”的这条历史记录？')) return
      remove.disabled = true
      try {
        await cutoutHistory.remove(entry.id)
        if (!el('historyWorkspace').hidden) await loadHistory(currentPage, selectedHistoryId)
      } catch (error) {
        if (token !== historyRevision) return
        remove.disabled = false
        el('historyStatus').textContent = error.status === 409 ? '账号已变化，请刷新工作台。' : '删除失败，请重试。'
      }
    }
    try {
      const blob = await cutoutHistory.getBlob(entry.id, entry.kind)
      if (token !== historyRevision) return
      if (!blob) throw Error()
      historyPreviewURL = URL.createObjectURL(blob)
      const image = el('historyImage'), link = el('historyDownload')
      link.href = historyPreviewURL
      link.download = entry.downloadName || (entry.name.replace(/\.[^.]+$/, '') || '图片') + '-抠图.png'
      const format = entry.kind === 'stamp' ? link.download.split('.').pop().toUpperCase() : 'PNG'
      link.textContent = '下载 ' + (format === 'DOCX' ? 'Word 文档' : format)
      link.hidden = false
      if ((entry.kind || 'cutout') === 'cutout') {
        el('historyExportOptions').hidden = false
        link.onclick = async event => {
          const color = cutoutExportColor(el, 'history')
          if (!color) return
          event.preventDefault()
          try {
            await downloadCutout(link, blob, color)
          } catch {
            if (token === historyRevision) el('historyPreviewStatus').textContent = '无法生成彩色背景图片，请重试。'
          }
        }
      }
      if (entry.kind === 'stamp' && !['image/png', 'image/jpeg'].includes(blob.type)) {
        el('historyPreviewStatus').textContent = '下载后可查看' + (format === 'ZIP' ? '各页图片。' : '盖章文档。')
        return
      }
      image.src = historyPreviewURL
      await image.decode()
      if (token !== historyRevision) return
      image.hidden = false
      el('historyPreviewStatus').textContent = ''
    } catch (error) {
      if (token === historyRevision) el('historyPreviewStatus').textContent = error.status === 409
        ? '账号已变化，请刷新工作台。' : '无法预览这条记录，可重新选择后重试。'
    }
  }
  async function loadHistory(page, preferredId) {
    const token = ++historyRevision
    currentPage = page
    clearHistoryPreview()
    el('historyPager').hidden = el('historyRetry').hidden = el('historyContent').hidden = true
    el('historyList').replaceChildren()
    el('historyStatus').textContent = '正在读取历史记录…'
    try {
      const filter = el('historyFilter').value
      const result = await cutoutHistory.list(page, filter)
      if (token !== historyRevision) return
      currentPage = result.page
      const entries = result.items
      if (!entries.length) {
        selectedHistoryId = undefined
        const label = {all:'处理', stamp:'盖章', upscale:'高清放大', cutout:'抠图'}[filter]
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
          : entry.kind === 'stamp' ? '自动盖章 · ' + entry.format.toUpperCase()
          : (entry.batch ? '批量抠图' : '单张抠图') + ' · ' + entry.mode
        meta.textContent = [allAccounts ? entry.ownerName || '账号 ' + entry.ownerId : '', operation, historyDate.format(entry.createdAt)]
          .filter(Boolean).join(' · ')
        button.type = 'button'
        button.append(name, meta)
        button.onclick = () => previewHistory(entry, button)
        row.append(button)
        rows.append(row)
      }
      el('historyList').append(rows)
      el('historyContent').hidden = false
      const pages = Math.ceil(result.total / result.pageSize)
      el('historyStatus').textContent = '共 ' + result.total + ' 条记录' + (pages > 1 ? ' · 第 ' + currentPage + ' / ' + pages + ' 页' : '')
      el('historyPrevious').disabled = currentPage <= 1
      el('historyNext').disabled = currentPage >= pages
      el('historyPager').hidden = pages <= 1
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
  el('historyPrevious').onclick = () => loadHistory(currentPage - 1)
  el('historyNext').onclick = () => loadHistory(currentPage + 1)
  el('historyRetry').onclick = () => loadHistory(currentPage)

  return {
    load(preferredId) { return loadHistory(1, preferredId) },
    refresh() {
      if (!el('historyWorkspace').hidden) void loadHistory(currentPage, selectedHistoryId)
    },
    close() {
      ++historyRevision
      selectedHistoryId = undefined
      clearHistoryPreview()
    },
  }
}
