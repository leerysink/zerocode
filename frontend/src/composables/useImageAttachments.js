// 附件队列：分档校验 → 候选图片压缩 → 立即上传；会话切换中止在途请求并清空。
// 分档以服务端魔数为准（ADR-0076）：这里的 kind 只是「要不要压缩」的预判，上传返回后以 data.kind 覆盖。
import { computed, reactive, ref } from 'vue'
import { uploadAttachment } from '../api'
import {
  compressImage, isImageCandidate, validateCompressed, validateIncoming,
} from '../utils/imageAttachments'

let seq = 0

export function useImageAttachments(sessionIdGetter) {
  const items = ref([])
  const error = ref('')
  const count = computed(() => items.value.length)
  const imageCount = computed(() =>
    items.value.filter((i) => i.kind !== 'file').length)
  const fileCount = computed(() => items.value.filter((i) => i.kind === 'file').length)
  const uploading = computed(() =>
    items.value.some((i) => i.status === 'compressing' || i.status === 'uploading'))
  const hasFailed = computed(() => items.value.some((i) => i.status === 'failed'))

  function readyItems() {
    return items.value
      .filter((i) => i.status === 'ready')
      .map(({ id, filename, mime, kind, size_bytes, url }) => ({ id, filename, mime, kind, size_bytes, url }))
  }

  function drop(item) {
    if (item.controller) item.controller.abort()
    if (item.previewUrl?.startsWith('blob:')) URL.revokeObjectURL(item.previewUrl)
    items.value = items.value.filter((i) => i !== item)
  }

  async function uploadOne(item, sid) {
    const isImage = item.kind !== 'file'
    let payload = item.file
    if (isImage) {
      item.status = 'compressing'
      payload = await compressImage(item.file)
      // 合计预算只算图片：文件附件不进上下文，不该挤占图片的 10MB
      const peers = items.value.filter((i) => i.status === 'ready' && i.kind !== 'file')
      const err = validateCompressed(payload, peers)
      if (err) {
        item.status = 'failed'
        item.error = err
        error.value = err
        return
      }
    } else {
      item.status = 'uploading'
    }
    item.controller = new AbortController()
    const { data } = await uploadAttachment(sid, payload, item.filename, item.controller.signal)
    if (sessionIdGetter() !== sid || !items.value.includes(item)) return
    item.id = data.id
    item.mime = data.mime
    item.kind = data.kind          // 服务端分档说了算：候选判错时卡片会跟着换档
    item.size_bytes = data.size_bytes
    item.url = data.url
    item.status = 'ready'
    item.error = ''
  }

  async function addFiles(files) {
    const sid = sessionIdGetter()
    if (!sid) { error.value = '请先选择会话'; return }
    error.value = ''
    for (const file of Array.from(files || [])) {
      const counts = {
        image: items.value.filter((i) => i.kind !== 'file').length,
        file: items.value.filter((i) => i.kind === 'file').length,
      }
      const err = validateIncoming(file, counts)
      if (err) { error.value = err; continue }
      const kind = isImageCandidate(file) ? 'image' : 'file'
      // reactive：uploadOne 直接改 item.status，裸对象不会触发依赖它的 computed/template
      const item = reactive({
        key: `a-${++seq}`,
        file,
        filename: file.name || (kind === 'image' ? '图片' : '文件'),
        kind,
        // 文件附件不建 blob 预览：卡片用不到，20MB 的文件没必要占内存
        previewUrl: kind === 'image' ? URL.createObjectURL(file) : '',
        status: kind === 'image' ? 'compressing' : 'uploading',
        error: '',
        controller: null,
      })
      items.value.push(item)
      try {
        await uploadOne(item, sid)
      } catch (e) {
        if (e?.name === 'CanceledError' || e?.code === 'ERR_CANCELED') {
          drop(item)
          continue
        }
        item.status = 'failed'
        item.error = e?.response?.data?.detail || '上传失败'
        error.value = item.error
      }
    }
  }

  async function retry(key) {
    const item = items.value.find((i) => i.key === key)
    if (!item) return
    error.value = ''
    if (item.controller) item.controller = null
    try {
      await uploadOne(item, sessionIdGetter())
    } catch (e) {
      item.status = 'failed'
      item.error = e?.response?.data?.detail || '上传失败'
      error.value = item.error
    }
  }

  function remove(key) {
    const item = items.value.find((i) => i.key === key)
    if (item) drop(item)
  }

  function clear() {
    for (const item of items.value) {
      if (item.controller) item.controller.abort()
      if (item.previewUrl?.startsWith('blob:')) URL.revokeObjectURL(item.previewUrl)
    }
    items.value = []
    error.value = ''
  }

  function mergeRejected(list) {
    for (const row of list || []) {
      if (items.value.some((i) => i.id === row.id)) continue
      const kind = row.kind === 'file' ? 'file' : 'image'
      items.value.push({
        key: `a-${++seq}`,
        file: null,
        filename: row.filename,
        kind,
        previewUrl: kind === 'image' ? row.url : '',
        status: 'ready',
        error: '',
        controller: null,
        id: row.id,
        mime: row.mime,
        size_bytes: row.size_bytes,
        url: row.url,
      })
    }
  }

  return {
    items, error, count, imageCount, fileCount, uploading, hasFailed,
    addFiles, remove, retry, clear, readyItems, mergeRejected,
  }
}
