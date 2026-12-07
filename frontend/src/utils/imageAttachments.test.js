import { describe, it, expect } from 'vitest'
import {
  CANDIDATE_IMAGE_MIMES, MAX_ATTACHMENTS, MAX_ATTACHMENT_BYTES, MAX_FILES,
  MAX_FILE_BYTES, MAX_MESSAGE_BYTES,
  MAX_SOURCE_BYTES, fileExt, formatBytes, isImageCandidate, newClientMsgId,
  validateCompressed, validateFileEntry, validateImageFile, validateIncoming,
} from './imageAttachments'

function file(name, type, size) {
  return { name, type, size }
}

describe('isImageCandidate', () => {
  it('四种图片是候选，其余不是', () => {
    for (const mime of CANDIDATE_IMAGE_MIMES) {
      expect(isImageCandidate(file('x', mime, 10))).toBe(true)
    }
    expect(isImageCandidate(file('x.svg', 'image/svg+xml', 10))).toBe(false)
    expect(isImageCandidate(file('x.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 10))).toBe(false)
    expect(isImageCandidate(file('x', '', 10))).toBe(false)
  })
})

describe('validateImageFile', () => {
  it('候选图片不再按类型拒绝', () => {
    expect(validateImageFile(file('x.png', 'image/png', 10), 0)).toBeNull()
  })

  it('超过 4 张拒绝', () => {
    expect(validateImageFile(file('x', 'image/png', 10), MAX_ATTACHMENTS))
      .toContain('最多')
  })

  it('原始文件超过 20MB 拒绝', () => {
    expect(validateImageFile(file('x', 'image/png', MAX_SOURCE_BYTES + 1), 0))
      .toContain('20MB')
  })
})

describe('validateFileEntry', () => {
  it('任意类型都收，只判数量与体积', () => {
    expect(validateFileEntry(file('a.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 10), 0)).toBeNull()
    expect(validateFileEntry(file('a.html', 'text/html', 10), 0)).toBeNull()
    expect(validateFileEntry(file('a', '', 10), 0)).toBeNull()
  })

  it('超过 4 个拒绝，且文案说「文件」', () => {
    expect(validateFileEntry(file('a.bin', '', 10), MAX_FILES)).toContain('个文件')
  })

  it('空文件拒绝（服务端同样拒，别白跑一趟）', () => {
    expect(validateFileEntry(file('a.txt', 'text/plain', 0), 0)).toContain('空')
  })

  it('超过 20MB 拒绝', () => {
    expect(validateFileEntry(file('a.pptx', '', MAX_FILE_BYTES + 1), 0)).toContain('20MB')
  })
})

describe('validateIncoming', () => {
  it('按候选与否分档计数', () => {
    expect(validateIncoming(file('a.png', 'image/png', 10), { image: 4, file: 0 }))
      .toContain('图片')
    expect(validateIncoming(file('a.docx', '', 10), { image: 4, file: 0 })).toBeNull()
    expect(validateIncoming(file('a.docx', '', 10), { image: 0, file: 4 })).toContain('文件')
  })
})

describe('fileExt', () => {
  it('取末段后缀并小写，无后缀给空串', () => {
    expect(fileExt('需求.DOCX')).toBe('docx')
    expect(fileExt('a/b.tar.gz')).toBe('gz')
    expect(fileExt('README')).toBe('')
    expect(fileExt('.env')).toBe('')
    expect(fileExt(null)).toBe('')
  })
})

describe('validateCompressed', () => {
  it('压缩后单张超过 5MB 拒绝', () => {
    expect(validateCompressed({ size: MAX_ATTACHMENT_BYTES + 1 }, []))
      .toContain('5MB')
  })

  it('本批合计超过 10MB 拒绝', () => {
    expect(validateCompressed({ size: 2 }, [{ size_bytes: MAX_MESSAGE_BYTES }]))
      .toContain('10MB')
  })

  it('合计未超限通过', () => {
    expect(validateCompressed({ size: 2 }, [{ size_bytes: 10 }])).toBeNull()
  })
})

describe('formatBytes', () => {
  it('按量级给 B / KB / MB', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(1024)).toBe('1.0 KB')
    expect(formatBytes(1024 * 1024)).toBe('1.0 MB')
  })
})

describe('newClientMsgId', () => {
  it('两次生成不重复', () => {
    expect(newClientMsgId()).not.toBe(newClientMsgId())
  })
})
