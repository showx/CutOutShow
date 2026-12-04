import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import test from 'node:test'
import {JSDOM} from 'jsdom'
import {createStampWorkspace} from '../static/stamp.js'

const page = await readFile(new URL('../preview.html', import.meta.url), 'utf8')
const wordType = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
const styleCatalog = {default:'auto', fonts:[
  {id:'template',label:'跟随章面'}, {id:'sans',label:'黑体'},
], effects:[
  {id:'template',label:'跟随章面'}, {id:'grain',label:'颗粒'}, {id:'distressed',label:'斑驳'},
], styles:[
  {id:'auto', label:'通用圆章'}, {id:'horgos', label:'霍尔果斯双语圆章'}, {id:'alternate', label:'斑驳圆章'},
]}

function waitFor(node, condition) {
  if (condition()) return Promise.resolve()
  return new Promise(resolve => {
    const observer = new node.ownerDocument.defaultView.MutationObserver(() => {
      if (condition()) { observer.disconnect(); resolve() }
    })
    observer.observe(node, {attributes:true, childList:true, subtree:true})
  })
}

function setup(t, loadStyles = () => Response.json(styleCatalog)) {
  const dom = new JSDOM(page)
  t.after(() => dom.window.close())
  const el = id => dom.window.document.getElementById(id)
  const catalogFetch = t.mock.method(globalThis, 'fetch', loadStyles)
  const onArchived = t.mock.fn()
  const controller = createStampWorkspace(el, 17, onArchived)
  catalogFetch.mock.restore()
  const urls = new Map()
  let serial = 0
  t.mock.method(URL, 'createObjectURL', blob => {
    const url = 'blob:stamp-' + ++serial
    urls.set(url, blob)
    return url
  })
  t.mock.method(URL, 'revokeObjectURL', url => urls.delete(url))
  const company = value => {
    el('stampCompany').value = value
    el('stampCompany').oninput()
  }
  const submit = () => el('stampForm').onsubmit({preventDefault() {}})
  return {controller, el, company, submit, urls, onArchived}
}

test('stamping uses the current document and company and clears obsolete downloads', async t => {
  const {controller, el, company, submit, urls, onArchived} = setup(t)
  await waitFor(el('stampFont'), () => !el('stampFont').disabled)
  const file = new File(['docx'], '授权书.DOCX')
  el('stampFormat').value = 'docx'
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response(new Blob(['png'], {type:'image/png'})))
  controller.addFiles([file])
  company('研发A & B有限公司')
  assert.equal(el('stampRun').disabled, false)
  await el('stampRender').onclick()
  assert.equal(el('stampCaption').textContent, '研发A & B有限公司 · 11 字 · 通用圆章')
  fetch.mock.mockImplementation(async (path, options) => {
    assert.equal(new URL(path, 'http://localhost').searchParams.get('name'), file.name)
    assert.equal(options.headers['X-Account-Id'], '17')
    assert.equal(new URL(path, 'http://localhost').searchParams.get('company'), '研发A & B有限公司')
    assert.equal(new URL(path, 'http://localhost').searchParams.get('font'), 'template')
    assert.equal(new URL(path, 'http://localhost').searchParams.get('effect'), 'template')
    assert.equal(options.body, file)
    assert.equal(options.headers['Content-Type'], wordType)
    return new Response(new Blob(['output'], {type:wordType}))
  })
  await submit()
  assert.equal(el('stampDownload').download, '授权书-已盖章.docx')
  assert.equal(el('stampDownload').hidden, false)
  assert.equal(onArchived.mock.callCount(), 1)
  assert.match(el('stampStatus').textContent, /已保存到盖章历史/)
  assert.equal(await urls.get(el('stampDownload').href).text(), 'output')
  controller.addFiles([new File(['doc'], '旧文件.doc')])
  assert.equal(el('stampRun').disabled, true)
  assert.equal(el('stampDownload').hasAttribute('href'), false)
  assert.equal(urls.size, 1)
})

test('late previews cannot replace the current company and a missing signatory opens manual placement', async t => {
  const {controller, el, company, submit, urls} = setup(t)
  let finishFirst
  const fetch = t.mock.method(globalThis, 'fetch', () => new Promise(resolve => { finishFirst = resolve }))
  company('第一家')
  const first = el('stampRender').onclick()
  company('第二家')
  fetch.mock.mockImplementation(async () => new Response(new Blob(['new'], {type:'image/png'})))
  await el('stampRender').onclick()
  finishFirst(new Response(new Blob(['old'], {type:'image/png'})))
  await first
  assert.equal(await urls.get(el('stampPreview').src).text(), 'new')
  assert.equal(el('stampCaption').textContent, '第二家 · 3 字 · 通用圆章')
  assert.equal(urls.size, 1)

  controller.addFiles([new File(['docx'], '示例.docx')])
  const angle = el('stampAngle').value
  fetch.mock.mockImplementation(async path => path === '/api/stamp/pages'
    ? Response.json({pages:[{widthMm:210, heightMm:297, canPlace:true, image:'data:image/png;base64,AA=='}]})
    : new Response('文档中找不到公司名称', {status:422}))
  await submit()
  assert.equal(el('stampManual').checked, true)
  assert.equal(el('stampDocumentStage').hidden, false)
  assert.match(el('stampPlacementHint').textContent, /未找到.*手动/)
  assert.equal(el('stampRun').disabled, true)
  assert.equal(el('stampAngle').value, angle)
  assert.equal(el('stampCompany').value, '第二家')
  assert.equal(el('stampDownload').hidden, true)
})

test('each imported document avoids both the previous initial angle and the last manual adjustment', async t => {
  const {controller, el} = setup(t)
  await waitFor(el('stampStyle'), () => !el('stampStyle').disabled)
  t.mock.method(Math, 'random', () => 0)
  const load = () => controller.addFiles([new File(['docx'], '授权书.docx')])
  load()
  assert.equal(el('stampAngle').value, '-5')
  el('stampAngle').value = '-4.5'
  el('stampAngle').oninput()
  load()
  assert.equal(el('stampAngle').value, '-4')
  el('stampAngle').value = '-5'
  el('stampAngle').oninput()
  load()
  assert.equal(el('stampAngle').value, '-4.5')
})

test('the style catalog supports fallback and retry without issuing duplicate loads', {timeout:3000}, async t => {
  const {el} = setup(t, async path => {
    assert.equal(path, '/api/stamp/styles')
    return new Response('', {status:503})
  })
  const retry = el('stampRetryStyles'), style = el('stampStyle')
  await waitFor(retry, () => !retry.hidden)
  assert.equal(style.value, 'auto')
  let finish
  const fetch = t.mock.method(globalThis, 'fetch', () => new Promise(resolve => { finish = resolve }))
  const loading = retry.onclick()
  await retry.onclick()
  assert.equal(fetch.mock.callCount(), 1)
  finish(Response.json(styleCatalog))
  await loading
  assert.deepEqual([...style.options].map(o => o.value), ['auto', 'horgos', 'alternate'])
  assert.equal(style.disabled, false)
  await retry.onclick()
  assert.equal(fetch.mock.callCount(), 1)
})

test('switching styles cancels stale previews and exports only the fields of the chosen style', {timeout:3000}, async t => {
  const {controller, el, company, submit, urls} = setup(t)
  const style = el('stampStyle'), serial = el('stampSerial'), uyghur = el('stampUyghur')
  await waitFor(style, () => !style.disabled)
  controller.addFiles([new File(['word'], '企业.docx')])
  company('同一家企业')
  let finish
  const fetch = t.mock.method(globalThis, 'fetch', () => new Promise(resolve => { finish = resolve }))
  const old = el('stampRender').onclick()
  const requests = []
  fetch.mock.mockImplementation(async path => {
    const url = new URL(path, 'http://localhost'), fields = Object.fromEntries(url.searchParams)
    if (url.pathname === '/api/stamp/uyghur-draft') return Response.json({uyghur:'شىركەت'})
    requests.push(fields)
    const doc = url.pathname.endsWith('document')
    return new Response(new Blob([doc ? 'out' : fields.style], {type:doc ? 'image/jpeg' : 'image/png'}))
  })
  style.value = 'horgos'
  await style.onchange()
  finish(new Response(new Blob(['stale'], {type:'image/png'})))
  await old
  await waitFor(el('stampPreview'), () => !el('stampPreview').hidden)
  assert.equal(await urls.get(el('stampPreview').src).text(), 'horgos')
  assert.equal(el('stampDetails').hidden, false)
  assert.equal(uyghur.dir, 'auto')
  serial.value = '0002x'; serial.oninput()
  assert.equal(el('stampRun').disabled, true)
  assert.match(el('stampDetailError').textContent, /编号/)
  serial.value = '00023'; serial.oninput()
  uyghur.value = 'ئ'.repeat(97); uyghur.oninput()
  assert.equal(el('stampRun').disabled, true)
  uyghur.value = 'شىركىتى'; uyghur.oninput()
  await el('stampRender').onclick()
  assert.equal(requests.at(-1).serial, '00023')
  await submit()
  assert.deepEqual([requests.at(-1).style, requests.at(-1).uyghur, requests.at(-1).serial], ['horgos','شىركىتى','00023'])
  style.value = 'alternate'
  await style.onchange()
  assert.equal(uyghur.hidden, true)
  assert.equal(uyghur.disabled, true)
  assert.equal(el('stampDetails').hidden, false)
  await submit()
  assert.equal(requests.at(-1).serial, '00023')
  assert.equal('uyghur' in requests.at(-1), false)
  style.value = 'auto'
  await style.onchange()
  await submit()
  assert.equal(el('stampDetails').disabled, true)
  assert.equal(requests.at(-1).style, 'auto')
  assert.equal('serial' in requests.at(-1), false)
  assert.equal('uyghur' in requests.at(-1), false)
})

test('bilingual stamps generate an editable draft, remind the user to check it, and use edits in previews and exports', {timeout:4000}, async t => {
  const {controller, el, company, submit} = setup(t)
  const style = el('stampStyle'), field = el('stampUyghur'), form = el('stampForm')
  await waitFor(style, () => !style.disabled)
  const generated = 'قورغاس چەكلىك شىركىتى', edited = 'قورغاس سودا چەكلىك شىركىتى'
  const drafts = [], previews = [], exports = []
  let draftUnavailable = false
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    const url = new URL(path, 'http://localhost')
    if (url.pathname === '/api/stamp/uyghur-draft') {
      drafts.push([options.method, url.searchParams.get('company')])
      if (draftUnavailable) return new Response('', {status:503})
      return Response.json({uyghur:generated})
    }
    if (url.pathname === '/api/stamp/preview') {
      previews.push(url.searchParams.get('uyghur'))
      return new Response(new Blob(['seal'], {type:'image/png'}))
    }
    assert.equal(url.pathname, '/api/stamp/document')
    exports.push(url.searchParams.get('uyghur'))
    return new Response(new Blob(['out'], {type:'image/jpeg'}))
  })
  controller.addFiles([new File(['word'], '盖章.docx')])
  company('霍尔果斯A & B有限公司')
  style.value = 'horgos'
  await style.onchange()
  await waitFor(form, () => field.value === generated)
  assert.deepEqual(drafts, [['POST', '霍尔果斯A & B有限公司']])
  assert.equal(field.disabled, false)
  assert.match(el('stampUyghurHint').textContent, /核对/)
  assert.equal(el('stampUyghurTools').hidden, false)
  field.value = edited
  field.oninput()
  await el('stampRender').onclick()
  await submit()
  assert.equal(previews.at(-1), edited)
  assert.deepEqual(exports, [edited])
  draftUnavailable = true
  await el('stampRegenerateUyghur').onclick()
  assert.equal(field.value, edited)
  assert.match(el('stampUyghurHint').textContent, /手动填写/)
  assert.doesNotMatch(el('stampCaption').textContent, /维文草稿未生成/)
  assert.equal(el('stampRun').disabled, false)
  field.value = ''
  field.oninput()
  await submit()
  assert.equal(exports.at(-1), '')
  assert.equal(drafts.length, 2)
  draftUnavailable = false
  await el('stampRegenerateUyghur').onclick()
  await waitFor(form, () => field.value === generated)
  assert.equal(drafts.length, 3)
})

test('a missing draft endpoint identifies a Chinese-only preview and a retry picks up the upgraded service', async t => {
  const {el, company} = setup(t)
  const style = el('stampStyle'), field = el('stampUyghur'), hint = el('stampUyghurHint'), caption = el('stampCaption')
  await waitFor(style, () => !style.disabled)
  const name = '我是一个测试仔', draft = 'ۋوشىيىگېسېشىزەي'
  let status = 400, lastPreview
  t.mock.method(globalThis, 'fetch', async path => {
    const url = new URL(path, 'http://localhost')
    if (url.pathname === '/api/stamp/uyghur-draft') {
      assert.equal(url.searchParams.get('company'), name)
      if (status === 200) return Response.json({uyghur:draft})
      return new Response('<html>Bad Request</html>', {status, headers:{'Content-Type':'text/html;charset=utf-8'}})
    }
    lastPreview = url.searchParams.get('uyghur')
    return new Response(new Blob(['seal'], {type:'image/png'}))
  })
  company(name)
  style.value = 'horgos'
  await style.onchange()
  const retry = el('stampRegenerateUyghur')
  for (const code of [400, 404, 405]) {
    if (code !== status) {
      status = code
      await retry.onclick()
    }
    assert.equal(field.value, '')
    assert.equal(field.disabled, false)
    assert.match(hint.textContent, /尚不支持.*重启.*手动填写/)
    assert.doesNotMatch(hint.textContent, /Bad Request|<html>/)
    assert.match(caption.textContent, /我是一个测试仔.*维文草稿未生成/)
    assert.equal(lastPreview, '')
  }
  status = 200
  await retry.onclick()
  assert.equal(field.value, draft)
  assert.equal(lastPreview, draft)
  assert.match(hint.textContent, /核对/)
  assert.doesNotMatch(caption.textContent, /维文草稿未生成/)
})

test('late drafts cannot overwrite another company or a manual correction', {timeout:5000}, async t => {
  const {el, company} = setup(t)
  const style = el('stampStyle'), field = el('stampUyghur'), form = el('stampForm')
  await waitFor(style, () => !style.disabled)
  const starts = new Map()
  const nextDraft = name => new Promise(resolve => starts.set(name, resolve))
  t.mock.method(globalThis, 'fetch', (path) => {
    const url = new URL(path, 'http://localhost')
    if (url.pathname === '/api/stamp/uyghur-draft') {
      return new Promise(resolve => starts.get(url.searchParams.get('company'))(resolve))
    }
    return Promise.resolve(new Response(new Blob(['seal'], {type:'image/png'})))
  })
  style.value = 'horgos'
  await style.onchange()
  const first = nextDraft('第一家公司')
  company('第一家公司')
  const finishFirst = await first
  const second = nextDraft('第二家公司')
  company('第二家公司')
  const finishSecond = await second
  finishSecond(Response.json({uyghur:'ئىككىنچى شىركەت'}))
  await waitFor(form, () => field.value === 'ئىككىنچى شىركەت')
  finishFirst(Response.json({uyghur:'بىرىنچى شىركەت'}))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(field.value, 'ئىككىنچى شىركەت')
  const third = nextDraft('第三家公司')
  company('第三家公司')
  const finishThird = await third
  field.value = 'ئۈچىنچى شىركەت'
  field.oninput()
  finishThird(Response.json({uyghur:'شىركەت'}))
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(field.value, 'ئۈچىنچى شىركەت')
})

test('switching ink before a font preview returns preserves the latest name, font and effect', {timeout:3000}, async t => {
  const {controller, el, company, submit, urls} = setup(t)
  const font = el('stampFont'), effect = el('stampEffect')
  await waitFor(font, () => !font.disabled)
  assert.deepEqual([...font.options].map(o => o.value), ['template','sans'])
  assert.deepEqual([...effect.options].map(o => o.value), ['template','grain','distressed'])
  controller.addFiles([new File(['word'], '章面.docx')])
  company('同一家企业')
  const requests = []
  let finish
  const fetch = t.mock.method(globalThis, 'fetch', (path, options) => {
    requests.push({query:new URL(path, 'http://localhost').searchParams, signal:options.signal})
    return new Promise(resolve => { finish = resolve })
  })
  font.value = 'sans'
  const stale = font.onchange()
  fetch.mock.mockImplementation(async (path, options) => {
    requests.push({query:new URL(path, 'http://localhost').searchParams, signal:options.signal})
    return new Response(new Blob(['latest'], {type:path.includes('/preview?') ? 'image/png' : 'image/jpeg'}))
  })
  effect.value = 'grain'
  await effect.onchange()
  finish(new Response(new Blob(['stale'], {type:'image/png'})))
  await stale
  assert.equal(requests[0].signal.aborted, true)
  assert.equal(await urls.get(el('stampPreview').src).text(), 'latest')
  assert.match(el('stampCaption').textContent, /黑体.*颗粒/)
  await submit()
  assert.deepEqual(requests.map(({query:q}) => [q.get('font'),q.get('effect')]),
    [['sans','template'], ['sans','grain'], ['sans','grain']])
})

test('a legacy catalog keeps template defaults without sending unsupported font or effect fields', {timeout:3000}, async t => {
  const {controller, el, company, submit} = setup(t, () => Response.json({default:'auto', styles:styleCatalog.styles}))
  await waitFor(el('stampStyle'), () => !el('stampStyle').disabled)
  assert.equal(el('stampFont').disabled, true)
  assert.equal(el('stampEffect').disabled, true)
  controller.addFiles([new File(['docx'], '兼容.docx')])
  company('同一家企业')
  const fetch = t.mock.method(globalThis, 'fetch', async path => {
    return new Response(new Blob(['ok'], {type:path.includes('/preview?') ? 'image/png' : 'image/jpeg'}))
  })
  await el('stampRender').onclick()
  await submit()
  assert.equal(fetch.mock.callCount(), 2)
  for (const call of fetch.mock.calls) {
    const query = new URL(call.arguments[0], 'http://localhost').searchParams
    assert.equal(query.has('font'), false)
    assert.equal(query.has('effect'), false)
  }
})

test('same-company marks preserve separate styles, bilingual text, numbers and artwork', {timeout:4000}, async t => {
  const {controller, el, company, submit, urls} = setup(t)
  const style = el('stampStyle'), serial = el('stampSerial'), uyghur = el('stampUyghur'), paper = el('stampPaper')
  const font = el('stampFont'), effect = el('stampEffect')
  await waitFor(style, () => !style.disabled)
  const exports = []
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    const url = new URL(path, 'http://localhost'), fields = url.searchParams
    if (url.pathname === '/api/stamp/uyghur-draft') return Response.json({uyghur:'شىركەت'})
    if (url.pathname.endsWith('/preview')) {
      return new Response(new Blob([[fields.get('style'),fields.get('serial') || '',fields.get('font'),fields.get('effect')].join('/')], {type:'image/png'}))
    }
    if (url.pathname.endsWith('/pages')) return Response.json({pages:[{widthMm:210, heightMm:297, image:'data:image/png;base64,AA==', canPlace:true}]})
    const [json] = (await options.body.text()).split('\n')
    exports.push(JSON.parse(json).stamps)
    return new Response(new Blob(['image'], {type:'image/jpeg'}))
  })
  controller.addFiles([new File(['word'], '样式测试.docx')])
  company('同一家企业')
  await el('stampRender').onclick()
  el('stampManual').click()
  await waitFor(paper, () => !paper.hidden)
  el('stampPageImage').onload()
  paper.getBoundingClientRect = () => ({width:500, height:700, left:0, top:0})
  const add = x => {
    paper.onpointerdown({target:paper, pointerId:1, button:0, clientX:x, clientY:100})
    paper.onpointerup({pointerId:1})
  }
  add(50)
  style.value = 'horgos'
  await style.onchange()
  font.value = 'sans'
  await font.onchange()
  effect.value = 'grain'
  await effect.onchange()
  uyghur.value = 'شىركىتى'; uyghur.oninput()
  serial.value = '0009'; serial.oninput()
  await el('stampRender').onclick()
  add(200)
  effect.value = 'distressed'
  await effect.onchange()
  serial.value = '0010'; serial.oninput()
  await el('stampRender').onclick()
  add(400)
  style.value = 'alternate'
  await style.onchange()
  font.value = 'template'
  await font.onchange()
  serial.value = '0042'; serial.oninput()
  await el('stampRender').onclick()
  add(450)
  const select = id => { el('stampMarkList').value = id; el('stampMarkList').onchange() }
  select('1')
  assert.equal(style.value, 'auto')
  assert.equal(el('stampDetails').hidden, true)
  assert.equal(font.value, 'template')
  assert.equal(effect.value, 'template')
  assert.equal(await urls.get(el('stampStyleSample').src).text(), 'auto//template/template')
  select('2')
  assert.equal(style.value, 'horgos')
  assert.equal(el('stampDetails').hidden, false)
  assert.equal(uyghur.value, 'شىركىتى')
  assert.equal(serial.value, '0009')
  assert.equal(font.value, 'sans')
  assert.equal(effect.value, 'grain')
  assert.equal(await urls.get(el('stampStyleSample').src).text(), 'horgos/0009/sans/grain')
  select('4')
  assert.equal(style.value, 'alternate')
  assert.equal(serial.value, '0042')
  assert.equal(uyghur.hidden, true)
  assert.equal(await urls.get(el('stampStyleSample').src).text(), 'alternate/0042/template/distressed')
  assert.equal(effect.value, 'distressed')
  await submit()
  assert.deepEqual(exports[0].map(({company, style, serial}) => [company, style, serial]), [
    ['同一家企业', 'auto', undefined], ['同一家企业', 'horgos', '0009'], ['同一家企业', 'horgos', '0010'], ['同一家企业','alternate','0042'],
  ])
  assert.equal('uyghur' in exports[0][0], false)
  assert.equal(exports[0][1].uyghur, 'شىركىتى')
  assert.equal('uyghur' in exports[0][3], false)
  assert.deepEqual(exports[0].map(({font, effect}) => [font, effect]), [
    ['template','template'], ['sans','grain'], ['sans','distressed'], ['template','distressed'],
  ])
})

test('manual marks retain their page, company, order and orientation across selection, deletion and all exports', async t => {
  const {controller, el, company, submit} = setup(t)
  const file = new File(['word'], '两页.docx')
  el('stampFormat').value = 'docx'
  const fetch = t.mock.method(globalThis, 'fetch', async (path, options) => {
    if (path.startsWith('/api/stamp/preview?')) return new Response(new Blob(['seal'], {type:'image/png'}))
    assert.equal(path, '/api/stamp/pages')
    assert.equal(options.body, file)
    const image = 'data:image/png;base64,AA=='
    return Response.json({pages:[
      {widthMm:210, heightMm:297, image, canPlace:false},
      {widthMm:297, heightMm:210, image, canPlace:true},
      {widthMm:210, heightMm:297, image, canPlace:true},
    ]})
  })
  controller.addFiles([file])
  assert.ok(Math.abs(el('stampAngle').value) >= 1 && Math.abs(el('stampAngle').value) <= 5)
  company('手动盖章有限公司')
  await el('stampRender').onclick()
  const rendered = new Promise(resolve => {
    const sheet = el('stampPageImage')
    const observer = new sheet.ownerDocument.defaultView.MutationObserver(() => { observer.disconnect(); resolve() })
    observer.observe(sheet, {attributes:true, attributeFilter:['src']})
  })
  el('stampManual').click()
  await rendered
  el('stampPageImage').onload()
  assert.equal(el('stampRun').disabled, true)
  assert.match(el('stampPageNotice').textContent, /无法定位/)
  assert.equal(el('stampPagePicker').hidden, false)
  const paper = el('stampPaper')
  paper.getBoundingClientRect = () => ({width:600, height:400, left:10, top:15})
  const down = (target, x, y) => paper.onpointerdown({target, pointerId:1, button:0, clientX:x, clientY:y})
  el('stampFormat').value = 'jpg'
  el('stampFormat').onchange()
  down(paper, 160, 110)
  paper.onpointerup({pointerId:1})
  assert.equal(el('stampRun').disabled, false)
  el('stampFormat').value = 'docx'
  el('stampFormat').onchange()
  assert.equal(el('stampRun').disabled, true)
  assert.match(el('stampWordWarning').textContent, /第 1 页/)
  el('stampDeleteMark').click()
  el('stampPage').value = '1'
  el('stampPage').onchange()
  el('stampPageImage').onload()
  down(paper, 310, 215)
  const mark = paper.querySelector('.stamp-mark')
  assert.equal(mark.hidden, false)
  assert.equal(mark.style.left, '50%')
  paper.onpointerup({pointerId:1})
  down(mark, 320, 220)
  paper.onpointermove({pointerId:1, clientX:380, clientY:320})
  paper.onpointerup({pointerId:1})
  assert.equal(el('stampRun').disabled, false)
  el('stampAngle').value = '-3.5'
  el('stampAngle').oninput()
  assert.equal(mark.querySelector('img').style.transform, 'rotate(-3.5deg)')
  down(paper, 420, 340)
  paper.onpointerup({pointerId:1})
  assert.equal(el('stampAngle').value, '-3.5')
  assert.equal(paper.querySelectorAll('.stamp-mark:not([hidden])').length, 2)
  const firstURL = mark.querySelector('img').src
  el('stampPage').value = '2'
  el('stampPage').onchange()
  el('stampPageImage').onload()
  company('另一家公司')
  await el('stampRender').onclick()
  down(paper, 160, 115)
  paper.onpointerup({pointerId:1})
  el('stampAngle').value = '4.5'
  el('stampAngle').oninput()
  assert.equal(paper.querySelectorAll('.stamp-mark:not([hidden])').length, 1)
  const selectMark = id => { el('stampMarkList').value = id; el('stampMarkList').onchange() }
  selectMark('2')
  el('stampPageImage').onload()
  assert.equal(el('stampPage').value, '1')
  assert.equal(el('stampCompany').value, '手动盖章有限公司')
  assert.equal(el('stampAngle').value, '-3.5')
  assert.equal(mark.querySelector('img').src, firstURL)
  selectMark('3')
  el('stampDeleteMark').click()
  assert.match(el('stampMarkCount').textContent, /2 枚/)
  company('')
  assert.equal(el('stampForm').noValidate, true)
  assert.equal(el('stampRun').disabled, false)
  const maxKb = el('stampMaxKb')
  maxKb.value = '2.5'; maxKb.oninput()
  assert.equal(el('stampRun').disabled, true)
  maxKb.value = '200'; maxKb.oninput()
  const types = {docx:wordType, pdf:'application/pdf', png:'application/zip', jpg:'application/zip'}
  fetch.mock.mockImplementation(async (path, options) => {
    const params = new URL(path, 'http://localhost').searchParams
    assert.equal(params.get('quality'), 'high')
    assert.equal(params.get('max_kb'), '200')
    assert.equal(params.get('limit_scope'), ['png','jpg'].includes(params.get('format')) ? 'page' : null)
    assert.equal(options.headers['Content-Type'], 'application/octet-stream')
    const [line, word] = (await options.body.text()).split('\n'), {stamps} = JSON.parse(line)
    assert.equal(word, 'word')
    assert.deepEqual(stamps.map(({company, page, angle}) => [company, page, angle]), [
      ['手动盖章有限公司', 2, -3.5], ['另一家公司', 3, 4.5],
    ])
    assert.ok(Math.abs(stamps[0].x - .6) < 1e-6)
    assert.ok(Math.abs(stamps[0].y - .75) < 1e-6)
    assert.equal(stamps[1].x, .25)
    assert.equal(stamps[1].y, .25)
    return new Response(new Blob(['export'], {type:types[params.get('format')]}))
  })
  for (const [format, extension] of [['docx','docx'], ['pdf','pdf'], ['png','zip'], ['jpg','zip']]) {
    el('stampFormat').value = format
    el('stampFormat').onchange()
    assert.equal(el('stampDownload').hidden, true)
    await submit()
    assert.equal(el('stampDownload').download, '两页-已盖章.' + extension)
    assert.equal(el('stampDownload').hidden, false)
  }
  el('stampUpright').click()
  assert.equal(el('stampAngle').value, '0')
  assert.equal(el('stampDownload').hidden, true)
})

test('image export defaults to JPG, supports single-page PNG and rejects a response with the wrong format', async t => {
  const {controller, el, company, submit} = setup(t)
  controller.addFiles([new File(['file'], '单页.docx')])
  company('示例公司')
  assert.equal(el('stampFormat').value, 'jpg')
  const fetch = t.mock.method(globalThis, 'fetch', async path => {
    const format = new URL(path, 'http://localhost').searchParams.get('format')
    return new Response(new Blob(['image'], {type:format === 'jpg' ? 'image/jpeg' : 'image/png'}))
  })
  await submit()
  assert.equal(el('stampDownload').download, '单页-已盖章.jpg')
  el('stampFormat').value = 'png'
  await submit()
  assert.equal(el('stampDownload').download, '单页-已盖章.png')
  fetch.mock.mockImplementation(async () => new Response(new Blob(['oops'], {type:wordType})))
  await submit()
  assert.equal(el('stampDownload').hidden, true)
  assert.match(el('stampStatus').textContent, /所选格式/)
})

test('quality and limits apply to the selected output, invalidate previous downloads, and report actual sizes', async t => {
  const {controller, el, company, submit} = setup(t)
  const quality = el('stampQuality'), maxKb = el('stampMaxKb'), scope = el('stampLimitScope')
  const format = el('stampFormat'), download = el('stampDownload'), status = el('stampStatus')
  const pick = (select, value) => { select.value = value; select.onchange() }
  const cap = value => { maxKb.value = value; maxKb.oninput() }
  controller.addFiles([new File(['word'], '质量测试.docx')])
  company('示例公司')
  const queries = []
  let packed = false, bytes = 1536
  t.mock.method(globalThis, 'fetch', async path => {
    const q = new URL(path, 'http://localhost').searchParams
    queries.push([q.get('format'), q.get('quality'), q.get('max_kb'), q.get('limit_scope')])
    const types = {docx:wordType, pdf:'application/pdf', jpg:'image/jpeg', png:'image/png'}
    return new Response(new Blob([new Uint8Array(bytes)], {type:packed ? 'application/zip' : types[q.get('format')]}))
  })
  assert.equal(quality.value, 'high')
  assert.equal(el('stampScopeRow').hidden, true)
  await submit()
  assert.deepEqual(queries.at(-1), ['jpg','high',null,null])
  assert.match(status.textContent, /JPG.*1\.5 KB/)
  pick(quality, 'standard')
  assert.equal(download.hidden, true)
  for (const invalid of ['0', '98305', '1.5', '-4', '1e2', '2 00', '200KB']) {
    cap(invalid)
    assert.equal(el('stampRun').disabled, true)
    assert.equal(maxKb.validity.customError, true)
    assert.match(el('stampLimitError').textContent, /1–98304/)
  }
  cap('98304')
  assert.equal(el('stampRun').disabled, false)
  cap('00200')
  assert.equal(el('stampScopeRow').hidden, false)
  await submit()
  assert.deepEqual(queries.at(-1), ['jpg','standard','200','page'])
  pick(format, 'png')
  packed = true; bytes = 220 * 1024
  await submit()
  assert.match(status.textContent, /ZIP 共 220 KB.*每张图片.*200 KB/)
  assert.equal(download.hidden, false)
  pick(scope, 'file')
  assert.equal(download.hidden, true)
  assert.match(el('stampLimitLabel').textContent, /文件/)
  await submit()
  assert.deepEqual(queries.at(-1), ['png','standard','200','file'])
  assert.match(status.textContent, /超过 200 KB/)
  assert.equal(download.hidden, true)
  bytes = 200 * 1024
  await submit()
  assert.match(status.textContent, /ZIP 共 200 KB/)
  assert.equal(download.hidden, false)
  for (const [kind, label] of [['pdf','PDF'], ['docx','Word']]) {
    pick(format, kind)
    assert.equal(download.hidden, true)
    assert.equal(el('stampScopeRow').hidden, true)
    assert.match(el('stampFormatHint').textContent, new RegExp('整份 ' + label))
    pick(quality, 'compact')
    packed = false; bytes = 42 * 1024
    await submit()
    assert.deepEqual(queries.at(-1), [kind,'compact','200',null])
    assert.match(status.textContent, new RegExp(label + '.*42 KB'))
  }
  pick(format, 'jpg')
  assert.equal(scope.value, 'file')
  assert.equal(el('stampScopeRow').hidden, false)
  cap('')
  assert.equal(el('stampScopeRow').hidden, true)
  assert.equal(download.hidden, true)
  await submit()
  assert.deepEqual(queries.at(-1), ['jpg','compact',null,null])
  cap('1')
  await submit()
  assert.equal(download.hidden, true)
  assert.match(status.textContent, /超过 1 KB/)
})

test('free typing previews the final name without blurring and respects composition and the character limit', {timeout:4000}, async t => {
  const {controller, el, company} = setup(t)
  const input = el('stampCompany'), clock = input.ownerDocument.defaultView
  const requests = []
  t.mock.method(globalThis, 'fetch', async path => {
    requests.push(path)
    return new Response(new Blob(['png'], {type:'image/png'}))
  })
  const previewed = new Promise(resolve => {
    const observer = new clock.MutationObserver(() => { observer.disconnect(); resolve() })
    observer.observe(el('stampCaption'), {childList:true})
  })
  controller.addFiles([new File(['docx'], '公司.docx')])
  assert.equal(input.hasAttribute('list'), false)
  input.dispatchEvent(new clock.Event('compositionstart'))
  company('公')
  company('公司')
  await new Promise(resolve => setTimeout(resolve, 450))
  assert.deepEqual(requests, [])
  input.dispatchEvent(new clock.Event('compositionend'))
  company('公司甲')
  company('公司甲乙')
  await previewed
  assert.equal(requests.length, 1)
  assert.equal(new URL(requests[0], 'http://localhost').searchParams.get('company'), '公司甲乙')
  assert.equal(el('stampCaption').textContent, '公司甲乙 · 4 字 · 通用圆章')
  company('𠮷'.repeat(48))
  assert.equal(el('stampRun').disabled, false)
  company('𠮷'.repeat(49))
  assert.equal(el('stampRun').disabled, true)
  assert.match(el('stampCount').textContent, /49 \/ 48/)
  assert.equal(input.validity.customError, true)
})
