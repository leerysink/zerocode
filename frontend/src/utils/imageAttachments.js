// 聊天附件：图片附件 / 文件附件两档的类型判定、体积校验与浏览器端压缩。
// 分档权威在服务端的魔数（ADR-0076），这里的候选判定只决定「要不要走 canvas 压缩」，
// 不是准入闸——任何类型都收。纯决策函数与 canvas 压缩分开，happy-dom 只测前者。
export const MAX_ATTACHMENTS = 4
export const MAX_FILES = 4
export const MAX_SOURCE_BYTES = 20 * 1024 * 1024
export const MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
export const MAX_FILE_BYTES = 20 * 1024 * 1024
export const MAX_MESSAGE_BYTES = 10 * 1024 * 1024
export const MAX_IMAGE_EDGE = 2048
export const TARGET_IMAGE_BYTES = 1.5 * 1024 * 1024
export const CANDIDATE_IMAGE_MIMES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif']

export function isImageCandidate(file) {
  return CANDIDATE_IMAGE_MIMES.includes(file.type)
}

export function fileExt(name) {
  const base = String(name || '').split(/[\\/]/).pop()
  const i = base.lastIndexOf('.')
  return i > 0 ? base.slice(i + 1).toLowerCase() : ''
}

export function validateImageFile(file, currentCount) {
  if (currentCount + 1 > MAX_ATTACHMENTS) return `最多 ${MAX_ATTACHMENTS} 张图片`
  if (file.size > MAX_SOURCE_BYTES) return '单张图片不能超过 20MB'
  return null
}

export function validateFileEntry(file, currentCount) {
  if (currentCount + 1 > MAX_FILES) return `最多 ${MAX_FILES} 个文件`
  if (!file.size) return '文件内容为空'
  if (file.size > MAX_FILE_BYTES) return '单个文件不能超过 20MB'
  return null
}

// 入口统一分档：候选图片走压缩链的校验，其余走文件档
export function validateIncoming(file, counts = {}) {
  return isImageCandidate(file)
    ? validateImageFile(file, counts.image || 0)
    : validateFileEntry(file, counts.file || 0)
}

export function validateCompressed(blob, items) {
  if (blob.size > MAX_ATTACHMENT_BYTES) return '压缩后图片仍超过 5MB，请换一张'
  const total = items.reduce((n, it) => n + (it.size_bytes || 0), 0) + blob.size
  if (total > MAX_MESSAGE_BYTES) return '单条消息图片合计不能超过 10MB'
  return null
}

export function formatBytes(n) {
  const v = Number(n) || 0
  if (v < 1024) return `${v} B`
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`
  return `${(v / (1024 * 1024)).toFixed(1)} MB`
}

export function newClientMsgId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID()
  return `c-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

async function decodeImage(file) {
  if (typeof createImageBitmap === 'function') {
    try {
      return await createImageBitmap(file)
    } catch {
      // Safari 旧版/动图解码失败：回退到 Image + object URL
    }
  }
  return await new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file)
    const img = new Image()
    img.onload = () => { URL.revokeObjectURL(url); resolve(img) }
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片解码失败')) }
    img.src = url
  })
}

function toBlob(canvas, quality) {
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error('图片压缩失败'))),
      'image/jpeg', quality)
  })
}

export async function compressImage(file) {
  const src = await decodeImage(file)
  const w = src.width || src.naturalWidth
  const h = src.height || src.naturalHeight
  if (!w || !h) throw new Error('图片解码失败')
  const scale = Math.min(1, MAX_IMAGE_EDGE / Math.max(w, h))
  const canvas = document.createElement('canvas')
  canvas.width = Math.max(1, Math.round(w * scale))
  canvas.height = Math.max(1, Math.round(h * scale))
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('浏览器不支持图片压缩')
  // JPEG 无透明通道：先铺白，避免透明区域变黑
  ctx.fillStyle = '#fff'
  ctx.fillRect(0, 0, canvas.width, canvas.height)
  ctx.drawImage(src, 0, 0, canvas.width, canvas.height)
  if (src.close) src.close()
  let blob = null
  for (const quality of [0.85, 0.7, 0.5]) {
    blob = await toBlob(canvas, quality)
    if (blob.size <= TARGET_IMAGE_BYTES) break
  }
  return blob
}
