export function cutoutExportColor(el, prefix) {
  return el(prefix + 'ExportBackground').value === 'color' ? el(prefix + 'ExportColor').value : null
}

export function resetCutoutExport(el, prefix) {
  el(prefix + 'ExportBackground').value = 'transparent'
}

export async function exportCutoutBlob(blob, color) {
  if (color == null) return blob
  const bitmap = await createImageBitmap(blob)
  const canvas = document.createElement('canvas')
  try {
    canvas.width = bitmap.width
    canvas.height = bitmap.height
    const context = canvas.getContext('2d')
    context.fillStyle = color
    context.fillRect(0, 0, canvas.width, canvas.height)
    context.drawImage(bitmap, 0, 0)
    return await new Promise((resolve, reject) => {
      canvas.toBlob(png => png ? resolve(png) : reject(new Error('无法生成 PNG 图片')), 'image/png')
    })
  } finally {
    bitmap.close()
    canvas.width = canvas.height = 0
  }
}

export async function downloadCutout(link, blob, color) {
  const filename = link.download
  const png = await exportCutoutBlob(blob, color)
  const download = link.ownerDocument.createElement('a')
  const url = URL.createObjectURL(png)
  try {
    download.href = url
    download.download = filename
    link.ownerDocument.body.append(download)
    download.click()
  } finally {
    download.remove()
    setTimeout(() => URL.revokeObjectURL(url), 60_000)
  }
}
