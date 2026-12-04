import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import test from 'node:test'
import {JSDOM} from 'jsdom'
import {setupAdminAccounts} from '../static/adminAccounts.js'

const page = await readFile(new URL('../admin.html', import.meta.url), 'utf8')
const sections = {single:'单张抠图', batch:'批量抠图', upscale:'高清放大', stamp:'自动盖章', history:'历史记录'}
const admin = {id:1, username:'主管', role:'admin', permissions:Object.keys(sections)}
const submit = {preventDefault() {}}

function accountPage(accounts, page = 1) {
  return Response.json({
    users:accounts.slice((page - 1) * 20, page * 20), sections, page, pageSize:20, total:accounts.length,
    managerCount:accounts.filter(user => user.role === 'admin').length,
    unassignedCount:accounts.filter(user => user.role !== 'admin' && !user.permissions.length).length,
  })
}

test('the workbench links administrators to the dedicated page and keeps the current tab open', async t => {
  const workspace = await readFile(new URL('../preview.html', import.meta.url), 'utf8')
  for (const role of ['user', 'admin']) {
    await t.test(role, async t => {
      const dom = new JSDOM(workspace, {url:'https://workbench.test/'})
      globalThis.window = dom.window
      globalThis.document = dom.window.document
      t.after(() => {
        dom.window.close()
        delete globalThis.window
        delete globalThis.document
      })
      document.getElementById('accountDialog').close = () => {}
      const fetch = t.mock.method(globalThis, 'fetch', async path => {
        assert.equal(path, '/account/me')
        return Response.json({user:{...admin, role}})
      })
      const {initialUser} = await import('../static/account.js?role=' + role)
      await initialUser
      const entry = document.getElementById('adminAccountsOpen')
      assert.equal(entry.hidden, role !== 'admin')
      assert.equal(entry.getAttribute('href'), '/admin')
      assert.equal(entry.target, '_blank')
      assert.equal(document.getElementById('adminAccountsDialog'), null)
      assert.equal(fetch.mock.callCount(), 1)
    })
  }
})

async function setup(t, user) {
  const dom = new JSDOM(page)
  t.after(() => dom.window.close())
  const el = id => dom.window.document.getElementById(id)
  await setupAdminAccounts(user, el)
  return el
}

test('ordinary accounts cannot initialize the management page', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', () => { throw Error('unexpected request') })
  const el = await setup(t, {id:2, role:'user'})
  assert.equal(fetch.mock.callCount(), 0)
  assert.equal(el('adminAccountForm').onsubmit, null)
})

test('an administrator can assign selected sections to a new backend account', async t => {
  const accounts = [admin]
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, options.method === 'POST' ? '/admin/accounts' : '/admin/accounts?page=1')
    assert.equal(options.headers['X-Account-Id'], '1')
    if (options.method === 'POST') {
      assert.deepEqual(JSON.parse(options.body), {username:'成员', password:'a-long-password', permissions:['stamp']})
      const user = {id:2, username:'成员', role:'user', permissions:['stamp']}
      accounts.unshift(user)
      return Response.json({user}, {status:201})
    }
    return accountPage(accounts)
  })
  const el = await setup(t, admin)
  const list = el('adminAccountList')
  assert.equal(list.querySelector('bdi').textContent, admin.username)
  assert.equal(list.querySelector('.member-role').textContent, '管理员')
  assert.equal(list.querySelector('.member-permissions').textContent, '全部栏目')
  assert.equal(list.querySelector('.member-action').textContent, '本人')
  assert.equal(list.querySelector('details'), null)
  assert.equal(el('adminAccountList').querySelector('form'), null)
  assert.equal(el('adminCreatePermissions').querySelector('input:checked'), null)
  el('adminCreatePermissions').querySelector('[value=stamp]').checked = true
  el('adminUsername').value = '成员'
  el('adminPassword').value = 'a-long-password'
  await el('adminAccountForm').onsubmit(submit)
  assert.equal(list.querySelector('summary bdi').textContent, '成员')
  assert.equal(list.querySelector('summary .member-permissions').textContent, '自动盖章')
  assert.match(el('adminCreateStatus').textContent, /已创建后台账号「成员」/)
  assert.equal(el('adminCreatePermissions').querySelector('input:checked'), null)
  assert.equal(el('adminPassword').value, '')
  assert.equal(el('adminAccountCount').textContent, '2')
  assert.equal(el('adminManagerCount').textContent, '1')
  assert.equal(el('adminUnassignedCount').textContent, '0')
})

test('duplicate username feedback leaves the form ready to correct', async t => {
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    if (options.method === 'POST') return Response.json({error:'这个用户名已被使用。'}, {status:409})
    return accountPage([admin])
  })
  const el = await setup(t, admin)
  el('adminUsername').value = '已存在'
  await el('adminAccountForm').onsubmit({preventDefault() {}})
  assert.equal(el('adminCreateError').textContent, '这个用户名已被使用。')
  assert.equal(el('adminUsername').value, '已存在')
  assert.equal(el('adminAccountFields').disabled, false)
  assert.equal(el('adminCreateStatus').textContent, '')
})

test('an existing account can lose its last section, with a retry after a failed save', async t => {
  const user = {id:2, username:'成员', role:'user', permissions:['single']}
  let attempts = 0
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    if (path === '/admin/accounts?page=1') return accountPage([admin,user])
    assert.equal(path, '/admin/accounts/permissions')
    assert.equal(options.method, 'POST')
    assert.equal(options.headers['X-Account-Id'], '1')
    assert.deepEqual(JSON.parse(options.body), {id:2, permissions:[]})
    if (++attempts === 1) return Response.json({error:'保存失败。'}, {status:503})
    return Response.json({user:{...user, permissions:[]}})
  })
  const el = await setup(t, admin)
  const details = el('adminAccountList').querySelector('details')
  details.open = true
  const form = details.querySelector('form')
  const single = form.querySelector('[value=single]')
  assert.equal(single.checked, true)
  single.checked = false
  await form.onsubmit(submit)
  assert.equal(details.open, true)
  assert.equal(single.checked, false)
  assert.equal(form.querySelector('[role=alert]').textContent, '保存失败。')
  await form.onsubmit(submit)
  assert.equal(attempts, 2)
  assert.equal(details.open, false)
  assert.match(details.querySelector('summary').textContent, /尚未分配栏目/)
  assert.equal(el('adminUnassignedCount').textContent, '1')
  assert.equal(form.querySelector('input:checked'), null)
})

test('failed loading disables account creation until retry fetches available sections', async t => {
  let available = false
  t.mock.method(globalThis, 'fetch', async () => available ? accountPage([admin]) : new Response(null, {status:503}))
  const el = await setup(t, admin)
  assert.equal(el('adminAccountFields').disabled, true)
  assert.equal(el('adminListRetry').hidden, false)
  available = true
  await el('adminListRetry').onclick()
  assert.equal(el('adminAccountFields').disabled, false)
  assert.equal(el('adminCreatePermissions').querySelectorAll('input').length, 5)
})

test('account pages keep global counts and retry the requested page', async t => {
  const accounts = Array.from({length:20}, (_, i) => ({id:i+2, username:'成员'+i, role:'user', permissions:[]}))
  accounts.push(admin)
  let fail = true
  t.mock.method(globalThis, 'fetch', async path => {
    if (path === '/admin/accounts?page=1') return accountPage(accounts)
    assert.equal(path, '/admin/accounts?page=2')
    if (fail) return new Response(null, {status:503})
    return accountPage(accounts, 2)
  })
  const el = await setup(t, admin)
  assert.equal(el('adminAccountList').children.length, 20)
  assert.equal(el('adminAccountPager').hidden, false)
  assert.equal(el('adminAccountPrev').disabled, true)
  assert.equal(el('adminManagerCount').textContent, '1')
  await el('adminAccountNext').onclick()
  assert.equal(el('adminAccountList').children.length, 20)
  assert.equal(el('adminListRetry').hidden, false)
  fail = false
  await el('adminListRetry').onclick()
  assert.equal(el('adminAccountList').children.length, 1)
  assert.equal(el('adminAccountList').querySelector('bdi').textContent, admin.username)
  assert.equal(el('adminAccountPage').textContent, '第 2 / 2 页')
  assert.equal(el('adminAccountCount').textContent, '21')
  assert.equal(el('adminUnassignedCount').textContent, '20')
  assert.equal(el('adminAccountNext').disabled, true)
  await el('adminAccountPrev').onclick()
  assert.equal(el('adminAccountList').children.length, 20)
})
