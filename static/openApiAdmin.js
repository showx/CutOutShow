import {workspaceFetch} from './workspaceFetch.js'

export function setupOpenApiAdmin(user, el = id => document.getElementById(id)) {
  if (user?.role !== 'admin') return
  const controls = el('apiAdminControls')
  const doc = controls.ownerDocument
  const window = doc.defaultView
  const status = el('apiAdminStatus')
  const keyList = el('apiKeyList')
  const keyValue = el('apiKeyValue')
  const scopeLabels = {cutout: '抠图', upscale: '高清放大', stamp: '盖章'}
  let newKeyId = null
  let pendingMutation = null
  let page = 1, retryPage = 1
  let confirmedEnabled = false
  let loadSequence = 0

  async function request(path, method = 'GET', payload) {
    const headers = {}
    if (method !== 'GET') headers['X-Account-Id'] = String(user.id)
    if (payload !== undefined) headers['Content-Type'] = 'application/json'
    let response
    try {
      response = await workspaceFetch('/admin/open-api' + path, {
        method, headers, credentials: 'same-origin', cache: 'no-store',
        body: payload === undefined ? undefined : JSON.stringify(payload),
      })
    } catch {
      throw new Error('无法连接服务，请检查网络后重试。')
    }
    if (!response.ok) {
      const details = await response.json().catch(() => ({}))
      throw new Error(details.error || '请求失败，请重新加载后重试。')
    }
    if (response.status !== 204) return response.json()
  }

  function clearNewKey() {
    newKeyId = null
    keyValue.value = ''
    el('apiNewKey').hidden = true
    el('apiKeyForm').hidden = false
  }

  function renderKeys(keys) {
    keyList.replaceChildren()
    for (const key of keys) {
      const item = doc.createElement('li')
      const info = doc.createElement('div')
      const name = doc.createElement('bdi')
      name.textContent = key.name
      const meta = doc.createElement('small')
      const date = new Date(key.createdAt * 1000)
      const permissions = key.scopes.map(scope => scopeLabels[scope]).join('、')
      meta.textContent = key.prefix + '… · ' + permissions + ' · ' + date.toLocaleString('zh-CN', {hour12: false})
      info.append(name, meta)
      const revoke = doc.createElement('button')
      revoke.type = 'button'
      revoke.textContent = '撤销'
      revoke.setAttribute('aria-label', '撤销 ' + key.name + ' 的密钥')
      revoke.addEventListener('click', () => {
        if (!window.confirm('撤销「' + key.name + '」的密钥？使用此密钥的应用将立即失去访问权限。')) return
        mutate(() => request('/keys/' + encodeURIComponent(key.id), 'DELETE'), () => {
          if (newKeyId === key.id) clearNewKey()
          return load(page, '已撤销「' + key.name + '」的密钥。')
        })
      })
      item.append(info, revoke)
      keyList.append(item)
    }
    el('apiNoKeys').hidden = keys.length > 0
  }

  async function load(target = 1, message = '') {
    const sequence = ++loadSequence
    retryPage = target
    controls.disabled = true
    keyList.replaceChildren()
    el('apiNoKeys').hidden = el('apiKeyPager').hidden = true
    status.textContent = '正在读取密钥列表…'
    el('apiAdminRetry').hidden = true
    try {
      if (pendingMutation) {
        await pendingMutation.catch(() => {})
        if (sequence !== loadSequence) return
      }
      const data = await request('?page=' + target)
      if (sequence !== loadSequence) return
      if (controls.hidden) confirmedEnabled = el('apiEnabled').checked = data.settings.enabled
      page = data.page
      const pages = Math.max(1, Math.ceil(data.total / data.pageSize))
      el('apiKeyPager').hidden = pages < 2
      el('apiKeyPrev').disabled = page <= 1
      el('apiKeyNext').disabled = page >= pages
      el('apiKeyPage').textContent = '第 ' + page + ' / ' + pages + ' 页 · 共 ' + data.total + ' 条'
      renderKeys(data.keys)
      controls.hidden = controls.disabled = false
      status.textContent = message
    } catch (error) {
      if (sequence !== loadSequence) return
      controls.disabled = controls.hidden
      status.textContent = message + error.message
      el('apiAdminRetry').hidden = false
    }
  }

  async function mutate(send, apply, rollback) {
    if (controls.disabled || pendingMutation) return
    const sequence = loadSequence
    controls.disabled = true
    status.textContent = '正在提交…'
    try {
      pendingMutation = send()
      const result = await pendingMutation
      if (sequence === loadSequence) await apply(result)
    } catch (error) {
      if (sequence === loadSequence) {
        rollback?.()
        status.textContent = error.message
      }
    } finally {
      pendingMutation = null
      if (sequence === loadSequence) controls.disabled = false
    }
  }

  function deactivate() {
    ++loadSequence
    clearNewKey()
    el('apiKeyForm').reset()
    controls.hidden = controls.disabled = true
  }
  el('apiAdminRetry').addEventListener('click', () => load(retryPage))
  el('apiKeyPrev').addEventListener('click', () => load(page - 1))
  el('apiKeyNext').addEventListener('click', () => load(page + 1))
  el('apiSettingsForm').addEventListener('submit', event => {
    event.preventDefault()
    const enabled = el('apiEnabled').checked
    mutate(() => request('/settings', 'POST', {enabled}), () => {
      confirmedEnabled = enabled
      status.textContent = enabled ? '开放 API 已启用。' : '开放 API 已停用。'
    }, () => {
      el('apiEnabled').checked = confirmedEnabled
    })
  })
  el('apiKeyForm').addEventListener('submit', event => {
    event.preventDefault()
    const name = el('apiKeyName').value.trim()
    if (!name) {
      status.textContent = '请输入应用名称。'
      el('apiKeyName').focus()
      return
    }
    const scopes = new window.FormData(el('apiKeyForm')).getAll('scope')
    if (!scopes.length) {
      status.textContent = '请至少选择一项允许调用的功能。'
      el('apiKeyForm').elements.namedItem('scope')[0].focus()
      return
    }
    mutate(() => request('/keys', 'POST', {name, scopes}), ({key, id}) => {
      newKeyId = id
      keyValue.value = key
      el('apiKeyForm').reset()
      el('apiKeyForm').hidden = true
      el('apiNewKey').hidden = false
      return load(1, '密钥已生成，请在离开此页面前复制。')
    })
  })
  el('apiCopyKey').addEventListener('click', async () => {
    const sequence = loadSequence
    try {
      await window.navigator.clipboard.writeText(keyValue.value)
      if (sequence !== loadSequence) return
      status.textContent = '密钥已复制。'
    } catch {
      if (sequence !== loadSequence) return
      keyValue.focus()
      keyValue.select()
      status.textContent = '请使用系统复制功能保存选中的密钥。'
    }
  })
  el('apiHideKey').addEventListener('click', () => {
    clearNewKey()
    el('apiKeyName').focus()
    status.textContent = '已隐藏密钥。'
  })
  window.addEventListener('pagehide', deactivate)
  return {activate: load, deactivate}
}
