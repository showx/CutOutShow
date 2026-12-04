import {workspaceFetch} from './workspaceFetch.js'

export function setupAdminAccounts(user, el = id => document.getElementById(id)) {
  if (user?.role !== 'admin') return

  const form = el('adminAccountForm')
  const fields = el('adminAccountFields')
  const list = el('adminAccountList')
  const listStatus = el('adminListStatus')
  const retry = el('adminListRetry')
  const pager = el('adminAccountPager')
  const previous = el('adminAccountPrev')
  const next = el('adminAccountNext')
  const createChoices = el('adminCreatePermissions')
  const error = el('adminCreateError')
  const status = el('adminCreateStatus')
  const doc = list.ownerDocument
  let sections
  let page = 1
  let pages = 1
  let retryPage = 1
  let unassignedCount = 0

  async function request(path, options = {}) {
    const headers = {'X-Account-Id':String(user.id), ...options.headers}
    let response
    try {
      response = await workspaceFetch(path, {
        cache:'no-store', credentials:'same-origin', ...options, headers,
      })
    } catch {
      throw new Error('无法连接账号服务，请稍后重试。')
    }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}))
      throw new Error(data.error || '账号服务暂时不可用。')
    }
    return response.json()
  }

  function post(path, payload) {
    return request(path, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload),
    })
  }

  function fillChoices(container, permissions) {
    const choices = Object.entries(sections).map(([key, title]) => {
      const label = doc.createElement('label')
      const input = doc.createElement('input')
      input.type = 'checkbox'
      input.value = key
      input.defaultChecked = permissions.includes(key)
      label.append(input, title)
      return label
    })
    container.replaceChildren(...choices)
  }

  function selection(container) {
    return Array.from(container.querySelectorAll('input:checked'), input => input.value)
  }

  function setBusy(busy) {
    fields.disabled = busy || !sections
    list.inert = busy
    retry.disabled = busy
    previous.disabled = busy || page <= 1
    next.disabled = busy || page >= pages
  }

  function accountRow(account) {
    const row = el('adminPermissionEditor').content.firstElementChild.cloneNode(true)
    const details = row.querySelector('details')
    const summary = details.querySelector('summary')
    const permissionsLabel = summary.querySelector('.member-permissions')
    const manager = account.role === 'admin'
    summary.querySelector('.member-initial').textContent = Array.from(account.username)[0].toUpperCase()
    summary.querySelector('bdi').textContent = account.username
    summary.querySelector('.member-role').textContent = manager ? '管理员' : '成员'
    if (manager || account.id === user.id) {
      permissionsLabel.textContent = manager ? '全部栏目' : permissionNames(account.permissions)
      summary.querySelector('.member-action').textContent = account.id === user.id ? '本人' : '—'
      const staticRow = doc.createElement('div')
      staticRow.className = summary.className
      staticRow.append(...summary.childNodes)
      row.replaceChildren(staticRow)
      return row
    }
    const editor = row.querySelector('form')
    const editorFields = editor.querySelector('fieldset')
    const choices = editor.querySelector('.admin-permission-choices')
    const editError = editor.querySelector('[role="alert"]')
    const editStatus = row.querySelector('[role="status"]')
    function showPermissions(permissions) {
      const assigned = permissionNames(permissions)
      permissionsLabel.textContent = assigned
      summary.setAttribute('aria-label', '调整「' + account.username + '」的栏目权限，当前为' + assigned)
      fillChoices(choices, permissions)
    }
    showPermissions(account.permissions)
    editor.onsubmit = async event => {
      event.preventDefault()
      if (list.inert || editorFields.disabled) return
      editorFields.disabled = true
      setBusy(true)
      editError.textContent = editStatus.textContent = ''
      try {
        const {user:updated} = await post('/admin/accounts/permissions', {
          id:account.id, permissions:selection(choices),
        })
        unassignedCount += Number(!updated.permissions.length) - Number(!account.permissions.length)
        el('adminUnassignedCount').textContent = unassignedCount
        account.permissions = updated.permissions
        showPermissions(account.permissions)
        details.open = false
        editStatus.textContent = '已保存栏目权限。'
      } catch (reason) {
        editError.textContent = reason.message
        return
      } finally {
        editorFields.disabled = false
        setBusy(false)
      }
      summary.focus()
    }
    return row
  }

  function permissionNames(permissions) {
    return permissions.map(key => sections[key]).join('、') || '尚未分配栏目'
  }

  async function loadList(requestedPage) {
    setBusy(true)
    retry.hidden = true
    listStatus.textContent = '正在加载账号…'
    try {
      const data = await request('/admin/accounts?page=' + requestedPage)
      if (!sections) {
        sections = data.sections
        fillChoices(createChoices, [])
      }
      list.replaceChildren(...data.users.map(accountRow))
      page = data.page
      pages = Math.max(1, Math.ceil(data.total / data.pageSize))
      unassignedCount = data.unassignedCount
      el('adminAccountCount').textContent = data.total
      el('adminManagerCount').textContent = data.managerCount
      el('adminUnassignedCount').textContent = unassignedCount
      el('adminAccountPage').textContent = '第 ' + page + ' / ' + pages + ' 页'
      pager.hidden = pages <= 1
      listStatus.textContent = ''
    } catch (reason) {
      retryPage = requestedPage
      listStatus.textContent = '无法加载账号列表。' + reason.message
      retry.hidden = false
    } finally {
      setBusy(false)
    }
  }

  retry.onclick = () => loadList(retryPage)
  previous.onclick = () => loadList(page - 1)
  next.onclick = () => loadList(page + 1)

  form.onsubmit = async event => {
    event.preventDefault()
    if (fields.disabled) return
    setBusy(true)
    error.textContent = status.textContent = ''
    try {
      const {user:created} = await post('/admin/accounts', {
        username:el('adminUsername').value, password:el('adminPassword').value,
        permissions:selection(createChoices),
      })
      form.reset()
      status.textContent = '已创建后台账号「' + created.username + '」。'
      await loadList(1)
    } catch (reason) {
      error.textContent = reason.message
    } finally {
      setBusy(false)
    }
  }
  return loadList(1)
}
