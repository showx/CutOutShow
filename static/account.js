async function requestAccount(action, credentials) {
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

async function readUser() {
  const response = await requestAccount('me')
  const {user} = await response.json()
  if (user === null) return null
  if (!Number.isSafeInteger(user?.id) || typeof user.username !== 'string') {
    throw new Error('无法确认当前账号，请刷新工作台。')
  }
  return user
}

// Keep one identity per page, including while an image is being processed.
export const initialUser = readUser()

const el = id => document.getElementById(id)
const workbench = el('workbench')
const dialog = el('accountDialog')
const openButton = el('accountOpen')
const fields = el('accountFields')
const switchButton = el('accountSwitch')
const submitButton = el('accountSubmit')
const password = el('accountPassword')
let user, mode, submitting = false

initialUser.then(value => {
  user = value
  if (!user) {
    showMode('login')
    el('accountUsername').focus({preventScroll:true})
    return
  }
  dialog.close()
  el('accountStage').classList.add('signed-in')
  el('accountName').textContent = user.username
  openButton.title = user.username + ' · 管理账号'
  openButton.disabled = false
  workbench.hidden = false
}, () => showMode('retry'))

function showMode(next) {
  mode = next
  const signIn = mode === 'login' || mode === 'register'
  el('accountForm').hidden = false
  el('accountClose').hidden = mode !== 'logout'
  fields.hidden = fields.disabled = !signIn
  switchButton.hidden = !signIn
  el('accountNameHint').hidden = el('accountPasswordHint').hidden = mode !== 'register'
  password.value = ''
  password.autocomplete = mode === 'register' ? 'new-password' : 'current-password'
  el('accountError').textContent = ''
  const labels = {
    login: ['登录工作台', '登录后即可抠图、放大图片和查看个人历史。', '登录'],
    register: ['创建账号', '注册后将自动登录，处理结果会保存到你的个人历史。', '注册并登录'],
    logout: ['退出账号', '退出后需要重新登录。此浏览器中打开的工作台会刷新，请先导出需要保留的结果。', '退出登录'],
    retry: ['连接失败', '暂时无法确认登录状态，请检查工作台服务后重试。', '重新连接'],
  }
  const [title, summary, submit] = labels[mode]
  el('accountTitle').textContent = title
  el('accountSummary').textContent = summary
  submitButton.textContent = submit
  switchButton.textContent = mode === 'register' ? '使用已有账号登录' : '注册新账号'
}

openButton.addEventListener('click', () => {
  if (!user) return
  showMode('logout')
  dialog.showModal()
})
switchButton.addEventListener('click', () => {
  showMode(mode === 'register' ? 'login' : 'register')
  el('accountUsername').focus()
})
el('accountClose').addEventListener('click', () => dialog.close())
dialog.addEventListener('cancel', event => {
  if (mode !== 'logout' || submitting) event.preventDefault()
})
dialog.addEventListener('close', () => el('accountForm').reset())

const sessionChangeKey = 'cutoutshow.account.changed'
function reloadWorkspace() {
  document.documentElement.style.visibility = 'hidden'
  location.reload()
}

function setSubmitting(busy) {
  submitting = busy
  fields.disabled = fields.hidden || busy
  for (const button of [switchButton, submitButton, el('accountClose')]) button.disabled = busy
}

el('accountForm').addEventListener('submit', async event => {
  event.preventDefault()
  if (submitting) return
  if (mode === 'retry') return reloadWorkspace()
  const credentials = mode === 'logout' ? {} : {
    username:el('accountUsername').value,
    password:password.value,
  }
  setSubmitting(true)
  el('accountError').textContent = ''
  try {
    await requestAccount(mode, credentials)
    try { localStorage.setItem(sessionChangeKey, String(Date.now())) } catch { /* Private browsing may restrict storage. */ }
    reloadWorkspace()
  } catch (error) {
    el('accountError').textContent = error.message
    setSubmitting(false)
  }
})

window.addEventListener('storage', event => {
  if (event.key === sessionChangeKey) reloadWorkspace()
})
window.addEventListener('workbench:signin-required', () => {
  if (user) reloadWorkspace()
})
window.addEventListener('pagehide', event => {
  if (event.persisted) workbench.hidden = true
})
window.addEventListener('pageshow', event => {
  if (event.persisted) reloadWorkspace()
})
document.addEventListener('visibilitychange', async () => {
  if (document.hidden || user === undefined) return
  try {
    if ((await readUser())?.id !== user?.id) reloadWorkspace()
  } catch { /* A temporary network failure does not establish a change of account. */ }
})
