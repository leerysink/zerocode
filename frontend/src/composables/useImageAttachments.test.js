// @vitest-environment happy-dom
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { watchEffect } from 'vue'

vi.mock('../api', () => ({ uploadAttachment: vi.fn() }))
vi.mock('../utils/imageAttachments', async (importOriginal) => ({
  ...(await importOriginal()),
  compressImage: vi.fn(),
}))

import { uploadAttachment } from '../api'
import { compressImage } from '../utils/imageAttachments'
import { useImageAttachments } from './useImageAttachments'

function file(name = 'a.png', type = 'image/png', size = 10) {
  return new File([new Uint8Array(size)], name, { type })
}

beforeEach(() => {
  vi.clearAllMocks()
  globalThis.URL.createObjectURL = vi.fn(() => 'blob:preview')
  globalThis.URL.revokeObjectURL = vi.fn()
  compressImage.mockResolvedValue(new Blob(['x'], { type: 'image/jpeg' }))
  // 桩扮演服务端：按文件名定档（真实判定是魔数，这里同构即可）
  uploadAttachment.mockImplementation(async (sid, blob, name) => ({
    data: {
      id: 1, filename: name, mime: blob.type || 'application/octet-stream',
      kind: /\.(png|jpe?g|webp|gif)$/i.test(name || '') ? 'image' : 'file',
      size_bytes: blob.size, url: '/api/attachments/1',
    },
  }))
})

it('addFiles 压缩并上传，readyItems 只含服务端字段', async () => {
  const c = useImageAttachments(() => 7)
  await c.addFiles([file()])
  expect(compressImage).toHaveBeenCalledTimes(1)
  expect(uploadAttachment).toHaveBeenCalledWith(7, expect.any(Blob), 'a.png', expect.anything())
  expect(c.items.value[0].status).toBe('ready')
  expect(c.readyItems()).toEqual([
    { id: 1, filename: 'a.png', mime: 'image/jpeg', kind: 'image', size_bytes: 1, url: '/api/attachments/1' },
  ])
})

it('超过 4 张不新增', async () => {
  const c = useImageAttachments(() => 7)
  await c.addFiles(Array.from({ length: 5 }, (_, i) => file(`a${i}.png`)))
  expect(c.items.value.length).toBe(4)
  expect(c.error.value).toContain('最多')
})

it('文件附件原样上传、不走压缩', async () => {
  const c = useImageAttachments(() => 7)
  await c.addFiles([file('需求.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')])
  expect(compressImage).not.toHaveBeenCalled()
  expect(uploadAttachment).toHaveBeenCalledWith(7, expect.any(File), '需求.docx', expect.anything())
  expect(c.items.value[0].kind).toBe('file')
  expect(c.fileCount.value).toBe(1)
  expect(c.imageCount.value).toBe(0)
})

it('两档各自计满，互不挤占', async () => {
  const c = useImageAttachments(() => 7)
  await c.addFiles(Array.from({ length: 4 }, (_, i) => file(`d${i}.docx`, 'application/msword')))
  expect(c.items.value.length).toBe(4)
  await c.addFiles([file('d4.docx', 'application/msword')])
  expect(c.error.value).toContain('个文件')
  // 文件档满了，图片档仍是空的
  await c.addFiles([file()])
  expect(c.imageCount.value).toBe(1)
  expect(c.items.value.length).toBe(5)
})

it('空文件与超 20MB 的文件在本地就拒掉', async () => {
  const c = useImageAttachments(() => 7)
  await c.addFiles([{ name: 'a.txt', type: 'text/plain', size: 0 }])
  expect(c.error.value).toContain('空')
  const d = useImageAttachments(() => 7)
  await d.addFiles([{ name: 'big.pptx', type: '', size: 21 * 1024 * 1024 }])
  expect(d.error.value).toContain('20MB')
})

it('服务端分档覆盖本地预判', async () => {
  uploadAttachment.mockResolvedValue({
    data: { id: 3, filename: 'tricky', mime: 'application/octet-stream', kind: 'file', size_bytes: 10, url: '/api/attachments/3' },
  })
  const c = useImageAttachments(() => 7)
  await c.addFiles([file()])
  expect(c.items.value[0].kind).toBe('file')
})

it('上传失败可单张重试', async () => {
  uploadAttachment.mockRejectedValueOnce({ response: { data: { detail: '上传失败' } } })
  const c = useImageAttachments(() => 7)
  await c.addFiles([file()])
  expect(c.items.value[0].status).toBe('failed')
  expect(c.hasFailed.value).toBe(true)
  await c.retry(c.items.value[0].key)
  expect(c.items.value[0].status).toBe('ready')
})

it('会话切换后晚到的上传结果不写回', async () => {
  let resolve
  uploadAttachment.mockReturnValue(new Promise((r) => { resolve = r }))
  let sid = 7
  const c = useImageAttachments(() => sid)
  const pending = c.addFiles([file()])
  await vi.waitFor(() => expect(uploadAttachment).toHaveBeenCalled())
  sid = 8
  c.clear()
  resolve({ data: { id: 1, filename: 'a.png', mime: 'image/png', size_bytes: 10, url: '/api/attachments/1' } })
  await pending
  expect(c.items.value).toEqual([])
})

it('上传状态变化驱动 uploading 响应式更新', async () => {
  const c = useImageAttachments(() => 7)
  const seen = []
  watchEffect(() => { seen.push(c.uploading.value) })
  await c.addFiles([file()])
  expect(seen).toContain(true) // 压缩/上传中至少触发过一次
  expect(seen[seen.length - 1]).toBe(false) // 完成后回到 false
  expect(c.uploading.value).toBe(false)
})

it('mergeRejected 直接标 ready 且按 id 去重', () => {
  const c = useImageAttachments(() => 7)
  const row = { id: 1, filename: 'a.png', mime: 'image/png', kind: 'image', size_bytes: 10, url: '/api/attachments/1' }
  c.mergeRejected([row, row])
  expect(c.items.value.length).toBe(1)
  expect(c.readyItems()).toEqual([row])
  expect(uploadAttachment).not.toHaveBeenCalled()
})

it('mergeRejected 保留文件档且不建 blob 预览', () => {
  const c = useImageAttachments(() => 7)
  c.mergeRejected([{ id: 2, filename: 'a.docx', mime: 'application/octet-stream', kind: 'file', size_bytes: 10, url: '/api/attachments/2' }])
  expect(c.fileCount.value).toBe(1)
  expect(c.items.value[0].previewUrl).toBe('')
})
