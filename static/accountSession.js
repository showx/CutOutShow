export async function requestAccount(action, credentials) {
  const options = {cache:'no-store', credentials:'same-origin'}
  if (credentials) {
    options.method = 'POST'
    options.headers = {'Content-Type':'application/json'}
    options.body = JSON.stringify(credentials)
  }
  let response
  try {
    response = await fetch('/account/' + action, options)
  } catch {
    throw new Error('无法连接账号服务，请检查网络后重试。')
  }
  if (!response.ok) {
    const details = await response.json().catch(() => ({}))
    throw new Error(details.error || '账号服务暂时不可用，请稍后重试。')
  }
  return response
}

export async function readUser() {
  const response = await requestAccount('me')
  const {user} = await response.json()
  if (user === null) return null
  if (!Number.isSafeInteger(user?.id) || typeof user.username !== 'string' || !Array.isArray(user.permissions)) {
    throw new Error('无法确认当前账号，请刷新工作台。')
  }
  return user
}

const sessionChangeKey = 'cutoutshow.account.changed'
export function reloadAccountPage() {
  document.documentElement.style.visibility = 'hidden'
  location.reload()
}

export function notifyAccountChange() {
  try { localStorage.setItem(sessionChangeKey, String(Date.now())) } catch { /* Private browsing may restrict storage. */ }
}

export function watchAccountSession(user, protectedContent) {
  window.addEventListener('storage', event => {
    if (event.key === sessionChangeKey) reloadAccountPage()
  })
  window.addEventListener('workbench:signin-required', () => {
    if (user) reloadAccountPage()
  })
  window.addEventListener('pagehide', event => {
    if (event.persisted) protectedContent.hidden = true
  })
  window.addEventListener('pageshow', event => {
    if (event.persisted) reloadAccountPage()
  })
  let checkingSession = false
  async function checkSession() {
    if (document.hidden || checkingSession) return
    checkingSession = true
    try {
      const current = await readUser()
      if (current?.id !== user?.id || current?.role !== user?.role ||
          JSON.stringify(current?.permissions) !== JSON.stringify(user?.permissions)) reloadAccountPage()
    } catch { /* A temporary network failure does not establish a change of account. */ }
    finally { checkingSession = false }
  }
  document.addEventListener('visibilitychange', checkSession)
  window.addEventListener('focus', checkSession)
  window.addEventListener('workbench:access-denied', checkSession)
}
