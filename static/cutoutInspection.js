// Outside stroke on the source pixel grid. A unit-radius round join covers
// a quarter disk in the diagonally adjacent pixel at an isolated corner.
const cornerCoverage = Math.PI / 4
const green = [5, 196, 0]

function compositeStrip(image, firstRow, endRow) {
  const { data, width, height } = image
  const alpha = new Uint8Array(width * height)
  for (let i = 0; i < alpha.length; i++) alpha[i] = data[i * 4 + 3]

  let hasTransparency = false
  let markedPixels = 0
  for (let y = firstRow; y < endRow; y++) {
    const above = Math.max(0, y - 1) * width
    const below = Math.min(height - 1, y + 1) * width
    for (let x = 0; x < width; x++) {
      const pixel = y * width + x
      const a = alpha[pixel]
      if (a === 255) continue
      hasTransparency = true
      const left = Math.max(0, x - 1), right = Math.min(width - 1, x + 1)
      const axial = Math.max(alpha[y * width + left], alpha[y * width + right], alpha[above + x], alpha[below + x])
      const diagonal = Math.max(alpha[above + left], alpha[above + right], alpha[below + left], alpha[below + right])
      // Dilation minus original coverage puts red only outside the original
      // alpha shape, including inner holes. Preserve soft edges and faint dots.
      const stroke = Math.max(0, axial - a, (diagonal - a) * cornerCoverage)
      if (stroke > 0) markedPixels++
      const background = 255 - a - stroke
      const index = pixel * 4
      data[index] = (data[index] * a + 255 * stroke + green[0] * background) / 255
      data[index + 1] = (data[index + 1] * a + green[1] * background) / 255
      data[index + 2] = data[index + 2] * a / 255
      data[index + 3] = 255
    }
  }
  return { hasTransparency, markedPixels }
}

function alphaStrip({ data, width }, firstRow, endRow) {
  let hasTransparency = false
  for (let i = firstRow * width * 4; i < endRow * width * 4; i += 4) {
    const alpha = data[i + 3]
    hasTransparency ||= alpha !== 255
    data[i] = data[i + 1] = data[i + 2] = alpha
    data[i + 3] = 255
  }
  return { hasTransparency, markedPixels: 0 }
}

export async function renderCutoutInspection(source, canvas, { signal, alphaOnly = false } = {}) {
  signal?.throwIfAborted()
  const width = source.naturalWidth ?? source.videoWidth ?? source.displayWidth ?? source.width?.baseVal?.value ?? source.width
  const height = source.naturalHeight ?? source.videoHeight ?? source.displayHeight ?? source.height?.baseVal?.value ?? source.height
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 1 || height < 1) {
    throw new Error('无法读取图片尺寸，请重新选择图片。')
  }
  if (source === canvas) throw new Error('请使用单独的画布显示边缘检查结果。')

  canvas.width = width
  canvas.height = height
  const output = canvas.getContext('2d')
  const scratch = canvas.ownerDocument.createElement('canvas')
  const stripHeight = Math.max(1, Math.floor(262144 / width))
  scratch.width = width
  scratch.height = Math.min(height, stripHeight + 2)
  const input = scratch.getContext('2d', { willReadFrequently: true })
  if (!output || !input) throw new Error('浏览器无法创建图片检查画布。')

  let hasTransparency = false
  let markedPixels = 0
  let lastYield = performance.now()
  try {
    for (let top = 0; top < height; top += stripHeight) {
      signal?.throwIfAborted()
      const bottom = Math.min(height, top + stripHeight)
      const readTop = Math.max(0, top - 1)
      const readHeight = Math.min(height, bottom + 1) - readTop
      input.clearRect(0, 0, width, readHeight)
      input.drawImage(source, 0, readTop, width, readHeight, 0, 0, width, readHeight)
      const image = input.getImageData(0, 0, width, readHeight)
      const part = alphaOnly ? alphaStrip(image, top - readTop, bottom - readTop) : compositeStrip(image, top - readTop, bottom - readTop)
      hasTransparency ||= part.hasTransparency
      markedPixels += part.markedPixels
      output.putImageData(image, 0, readTop, 0, top - readTop, width, bottom - top)
      if (bottom < height && performance.now() - lastYield >= 16) {
        await new Promise(resolve => setTimeout(resolve, 0))
        lastYield = performance.now()
      }
    }
  } catch (error) {
    if (error?.name === 'SecurityError') {
      throw new Error('浏览器无法读取这张图片的像素，请从本机导入图片。', { cause: error })
    }
    throw error
  } finally {
    scratch.width = 0
    scratch.height = 0
  }
  return { hasTransparency, markedPixels }
}
