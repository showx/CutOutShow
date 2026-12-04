import {readUser, watchAccountSession} from './accountSession.js'
import {setupAdminAccounts} from './adminAccounts.js'
import {setupOpenApiAdmin} from './open-api-admin.js'

const el = id => document.getElementById(id)

async function start() {
  let user
  try {
    user = await readUser()
  } catch (error) {
    el('sessionStatus').textContent = error.message
    el('sessionRetry').hidden = false
    return
  }
  if (user?.role !== 'admin') {
    location.replace('/')
    return
  }

  watchAccountSession(user, document.body)
  el('currentName').textContent = user.username
  el('identity').hidden = false
  el('sessionStatus').hidden = true
  const api = setupOpenApiAdmin(user)
  let previousView
  let accountsInitialized = false

  function navigate() {
    const view = {'#api': 'api', '#create': 'create'}[location.hash] || 'accounts'
    if (previousView === view) return
    if (previousView === 'api') api.deactivate()
    if (previousView === 'create') {
      el('adminAccountForm').reset()
      el('adminCreateStatus').textContent = el('adminCreateError').textContent = ''
    }

    const isApi = view === 'api'
    const isCreate = view === 'create'
    const title = isApi ? '开放 API' : isCreate ? '创建账号' : '账号管理'
    el('accountViews').hidden = isApi
    el('apiView').hidden = !isApi
    el('createView').hidden = !isCreate
    el('accountDirectory').hidden = isCreate
    el('createLink').hidden = isCreate
    el('listLink').hidden = !isCreate
    el('accountHeading').textContent = title
    el('accountIntro').textContent = isCreate ? '设置登录凭据，并选择成员可以使用的工作台栏目。' : '查看工作台成员，管理各账号的栏目访问权限。'
    const currentLink = el(isApi ? 'apiLink' : 'accountsLink')
    el(isApi ? 'accountsLink' : 'apiLink').removeAttribute('aria-current')
    currentLink.setAttribute('aria-current', 'page')
    document.title = title + ' · CutOutShow 后台管理'

    if (isApi) api.activate()
    else if (!accountsInitialized) {
      accountsInitialized = true
      setupAdminAccounts(user)
    }
    if (previousView) {
      window.scrollTo(0, 0)
      el(isApi ? 'apiHeading' : 'accountHeading').focus({preventScroll: true})
    }
    previousView = view
  }

  el('adminContent').hidden = false
  navigate()
  window.addEventListener('hashchange', navigate)
}

el('sessionRetry').onclick = () => location.reload()
start()
