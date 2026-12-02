import { describe, expect, it } from 'vitest'

import { ALLOWED_UPLOAD_EXTENSIONS, fileService } from '@/services/fileService'

const makeFile = (name: string, type: string, size = 1024) =>
  new File(['x'.repeat(size)], name, { type })

describe('fileService.validateFile', () => {
  it('rejects disallowed extensions before upload (both picker and drag-drop use it)', () => {
    for (const name of ['evil.exe', 'script.sh', 'page.html', 'archive.exe']) {
      const result = fileService.validateFile(makeFile(name, 'application/octet-stream'), {
        allowedTypes: ALLOWED_UPLOAD_EXTENSIONS,
      })
      expect(result.valid).toBe(false)
    }
  })

  it('accepts the backend allowlist, case-insensitively', () => {
    for (const name of ['doc.pdf', 'sheet.XLSX', 'photo.JPG', 'clip.Mp4', 'notes.MD']) {
      const result = fileService.validateFile(makeFile(name, 'application/octet-stream'), {
        allowedTypes: ALLOWED_UPLOAD_EXTENSIONS,
      })
      expect(result.valid).toBe(true)
    }
  })

  it('still enforces the size limit', () => {
    const result = fileService.validateFile(makeFile('big.pdf', 'application/pdf', 11 * 1024 * 1024), {
      maxSize: 10,
      allowedTypes: ALLOWED_UPLOAD_EXTENSIONS,
    })
    expect(result.valid).toBe(false)
  })

  it('mirrors the backend allowlist (26 extensions)', () => {
    expect(ALLOWED_UPLOAD_EXTENSIONS).toHaveLength(26)
    for (const ext of ['.pdf', '.docx', '.png', '.mp4', '.zip']) {
      expect(ALLOWED_UPLOAD_EXTENSIONS).toContain(ext)
    }
  })
})
