import {workspaceFetch} from './workspaceFetch.js'

// Keep the original PNG bytes for compositing. A canvas round trip would
// quantize RGB in low-alpha hair, veil and glow pixels outside the edited box.
async function imageBytes(image, signal) {
  if (image instanceof Blob) return image
  const url = image?.currentSrc || image?.src
  if (!url) throw new Error('无法读取预览图片，请重新选择对象。')
  const response = await fetch(url, { signal })
  if (!response.ok) throw new Error('预览图片已失效，请重新选择对象。')
  return response.blob()
}

export async function composeSamSelection({ source, base, mask, action, box, id, signal }) {
  const kind = !base ? 'empty' : base === source ? 'source' : 'file'
  const [baseBlob, maskBlob] = await Promise.all([
    kind === 'file' ? imageBytes(base, signal) : null,
    imageBytes(mask, signal),
  ])
  async function submit(sourceBlob) {
    const header = {
      id, action, box, base: kind,
      sourceBytes: sourceBlob?.size ?? 0, baseBytes: baseBlob?.size ?? 0, maskBytes: maskBlob.size,
    }
    const parts = [JSON.stringify(header), '\n']
    if (sourceBlob) parts.push(sourceBlob)
    if (baseBlob) parts.push(baseBlob)
    parts.push(maskBlob)
    return workspaceFetch('/sam/composite', {
      method: 'POST', body: new Blob(parts, { type: 'application/octet-stream' }), signal,
    })
  }
  let response = await submit(id ? null : await imageBytes(source, signal))
  // Another tab may have replaced the server's single cached image between
  // the box prediction and compositing. Keep this tab's preview independent.
  if (id && response.status === 410) response = await submit(await imageBytes(source, signal))
  if (!response.ok) throw new Error(await response.text() || '未能生成选区预览，请重试。')
  return response.blob()
}
