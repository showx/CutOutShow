import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import test from 'node:test'
import {JSDOM} from 'jsdom'
import {setupOpenApiAdmin} from '../static/openApiAdmin.js'

const page = await readFile(new URL('../admin.html', import.meta.url), 'utf8')
const settled = () => new Promise(resolve => setImmediate(resolve))

test('only admins can open the API panel, grant scopes, view a new key once and revoke it', async t => {
  const {window} = new JSDOM(page)
  t.after(() => window.close())
  const el = id => window.document.getElementById(id)
  assert.equal(setupOpenApiAdmin({id:2, role:'user'}, el), undefined)

  const record = {id:17, name:'合同系统', scopes:['stamp'], prefix:'key_abcd', createdAt:1700000000}
  const secret = 'key_abcd_only_shown_once'
  let keys = []
  t.mock.method(globalThis, 'fetch', async (path, {method, headers, body}) => {
    if (method === 'GET' && path === '/admin/open-api?page=1') {
      return Response.json({settings:{enabled:true}, keys, total:keys.length, page:1, pageSize:20})
    }
    assert.equal(headers['X-Account-Id'], '1')
    if (path === '/admin/open-api/settings') {
      assert.deepEqual(JSON.parse(body), {enabled:false})
      return Response.json({error:'保存失败'}, {status:503})
    }
    if (method === 'POST' && path === '/admin/open-api/keys') {
      assert.deepEqual(JSON.parse(body), {name:record.name, scopes:record.scopes})
      keys = [record]
      return Response.json({...record, key:secret}, {status:201})
    }
    assert.equal(path, '/admin/open-api/keys/17')
    assert.equal(method, 'DELETE')
    keys = []
    return new Response(null, {status:204})
  })
  const panel = setupOpenApiAdmin({id:1, role:'admin'}, el)
  await panel.activate()
  el('apiEnabled').checked = false
  el('apiSettingsForm').requestSubmit()
  await settled()
  assert.equal(el('apiEnabled').checked, true)
  assert.equal(el('apiAdminStatus').textContent, '保存失败')

  el('apiKeyName').value = record.name
  el('apiKeyForm').requestSubmit()
  assert.match(el('apiAdminStatus').textContent, /至少选择/)
  el('apiKeyForm').querySelector('input[value=stamp]').checked = true
  el('apiKeyForm').requestSubmit()
  await settled()
  assert.equal(el('apiNewKey').hidden, false)
  assert.equal(el('apiKeyValue').value, secret)
  assert.match(el('apiKeyList').textContent, /合同系统.*盖章/)
  panel.deactivate()
  assert.equal(el('apiKeyValue').value, '')
  await panel.activate()
  assert.equal(el('apiNewKey').hidden, true)
  assert.ok(!el('apiKeyList').textContent.includes(secret))

  const confirm = t.mock.method(window, 'confirm', () => false)
  el('apiKeyList').querySelector('button').click()
  assert.equal(keys.length, 1)
  confirm.mock.mockImplementation(() => true)
  el('apiKeyList').querySelector('button').click()
  await settled()
  assert.equal(keys.length, 0)
  assert.equal(el('apiNoKeys').hidden, false)
})

test('changing admin sections during key creation never redisplays a late secret', async t => {
  const {window} = new JSDOM(page)
  t.after(() => window.close())
  const el = id => window.document.getElementById(id)
  let finishCreation
  const keys = []
  t.mock.method(globalThis, 'fetch', async (path, {method}) => {
    if (method === 'GET') return Response.json({settings:{enabled:true}, keys, total:keys.length, page:1, pageSize:20})
    return new Promise(resolve => {
      finishCreation = () => {
        const record = {id:9, name:'应用', prefix:'key_1234', scopes:['stamp'], createdAt:1700000000}
        keys.push(record)
        resolve(Response.json({...record, key:'one-time-secret'}, {status:201}))
      }
    })
  })
  const panel = setupOpenApiAdmin({id:1, role:'admin'}, el)
  await panel.activate()
  el('apiKeyName').value = '应用'
  el('apiKeyForm').querySelector('input[value=stamp]').checked = true
  el('apiKeyForm').requestSubmit()
  panel.deactivate()
  const reload = panel.activate()
  finishCreation()
  await reload
  assert.match(el('apiKeyList').textContent, /应用/)
  assert.equal(el('apiNewKey').hidden, true)
  assert.equal(el('apiKeyValue').value, '')
})

test('key pages fetch older records and recover after the last key on a page is revoked', async t => {
  const {window} = new JSDOM(page)
  t.after(() => window.close())
  const el = id => window.document.getElementById(id)
  const keys = Array.from({length:21}, (_, i) => ({
    id:21 - i, name:'应用 ' + (21 - i), prefix:'key_test', scopes:['stamp'], createdAt:1700000000,
  }))
  const requested = []
  t.mock.method(globalThis, 'fetch', async (path, {method}) => {
    if (method === 'DELETE') {
      assert.equal(path, '/admin/open-api/keys/1')
      keys.pop()
      return new Response(null, {status:204})
    }
    const target = Number(new URL(path, 'http://localhost').searchParams.get('page'))
    requested.push(target)
    const page = Math.min(target, Math.ceil(keys.length / 20))
    return Response.json({settings:{enabled:false}, keys:keys.slice((page - 1) * 20, page * 20),
      total:keys.length, page, pageSize:20})
  })
  await setupOpenApiAdmin({id:1, role:'admin'}, el).activate()
  assert.equal(el('apiKeyPager').hidden, false)
  assert.equal(el('apiKeyPrev').disabled, true)
  assert.equal(el('apiKeyList').children.length, 20)
  el('apiKeyNext').click()
  await settled()
  assert.equal(el('apiKeyNext').disabled, true)
  assert.equal(el('apiKeyList').children.length, 1)
  t.mock.method(window, 'confirm', () => true)
  el('apiKeyList').querySelector('button').click()
  await settled()
  assert.deepEqual(requested, [1, 2, 2])
  assert.equal(el('apiKeyPager').hidden, true)
  assert.equal(el('apiKeyList').children.length, 20)
})
