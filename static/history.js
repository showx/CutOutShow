import {workspaceFetch} from './workspaceFetch.js'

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
    async list() { return (await historyRequest(owner, '/history')).json() },
    async getBlob(id) { return (await historyRequest(owner, '/history/' + id + '/image')).blob() },
    remove(id) { return historyRequest(owner, '/history/' + id, {method:'DELETE'}) },
  }
}
