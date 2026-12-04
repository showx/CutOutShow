import {requestAccount, readUser, watchAccountSession, notifyAccountChange, reloadAccountPage} from './accountSession.js'

// Keep one identity per page, including while an image is being processed.
export const initialUser = readUser()

const el = id => document.getElementById(id)
const workbench = el('workbench')
const dialog = el('accountDialog')
const openButton = el('accountOpen')
const fields = el('accountFields')
const submitButton = el('accountSubmit')
const password = el('accountPassword')
let user, mode, submitting = false

initialUser.then(value => {
  user = value
  watchAccountSession(user, workbench)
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
  el('adminAccountsOpen').hidden = user.role !== 'admin'
  workbench.hidden = false
}, () => showMode('retry'))

function showMode(next) {
  mode = next
  el('accountForm').hidden = false
  el('accountClose').hidden = mode !== 'logout'
  fields.hidden = fields.disabled = mode !== 'login'
  password.value = ''
  el('accountError').textContent = ''
  const labels = {
    login: ['登录工作台', '请输入用户名和密码。需要账号请联系管理员。', '登录'],
    logout: ['退出账号', '退出后需要重新登录。此浏览器中打开的工作台会刷新，请先导出需要保留的结果。', '退出登录'],
    retry: ['连接失败', '暂时无法确认登录状态，请检查工作台服务后重试。', '重新连接'],
  }
  const [title, summary, submit] = labels[mode]
  el('accountTitle').textContent = title
  el('accountSummary').textContent = summary
  submitButton.textContent = submit
}

openButton.addEventListener('click', () => {
  if (!user) return
  showMode('logout')
  dialog.showModal()
})
el('accountClose').addEventListener('click', () => dialog.close())
dialog.addEventListener('cancel', event => {
  if (mode !== 'logout' || submitting) event.preventDefault()
})
dialog.addEventListener('close', () => el('accountForm').reset())

function setSubmitting(busy) {
  submitting = busy
  fields.disabled = fields.hidden || busy
  submitButton.disabled = el('accountClose').disabled = busy
}

el('accountForm').addEventListener('submit', async event => {
  event.preventDefault()
  if (submitting) return
  if (mode === 'retry') return reloadAccountPage()
  const credentials = mode === 'logout' ? {} : {
    username:el('accountUsername').value,
    password:password.value,
  }
  setSubmitting(true)
  el('accountError').textContent = ''
  try {
    await requestAccount(mode, credentials)
    notifyAccountChange()
    reloadAccountPage()
  } catch (error) {
    el('accountError').textContent = error.message
    setSubmitting(false)
  }
})
