import { describe, expect, it } from 'vitest'

import { escapeHtml, sanitizeHtml } from './sanitize'

describe('sanitizeHtml (B-06)', () => {
  it('removes script tags and event handlers', () => {
    const cleaned = sanitizeHtml(
      '<script>alert(1)</script><p onclick="alert(1)">hi</p><img src=x onerror="alert(1)">',
    )
    expect(cleaned).not.toContain('<script')
    expect(cleaned).not.toContain('onclick')
    expect(cleaned).not.toContain('onerror')
    expect(cleaned).toContain('hi')
  })

  it('strips javascript: hrefs but keeps safe links and formatting', () => {
    const cleaned = sanitizeHtml(
      '<a href="javascript:alert(1)">bad</a> <strong>bold</strong> ' +
        '<a href="https://example.com" target="_blank" rel="noopener noreferrer">good</a>',
    )
    expect(cleaned).not.toContain('javascript:')
    expect(cleaned).toContain('<strong>bold</strong>')
    expect(cleaned).toContain('href="https://example.com"')
  })

  it('removes svg/iframe payloads', () => {
    const cleaned = sanitizeHtml(
      '<svg onload="alert(1)"></svg><iframe src="https://evil.example"></iframe>ok',
    )
    expect(cleaned).not.toContain('<svg')
    expect(cleaned).not.toContain('<iframe')
    expect(cleaned).not.toContain('onload')
    expect(cleaned).toContain('ok')
  })
})

describe('escapeHtml (B-06)', () => {
  it('escapes markup so user text renders as text', () => {
    expect(escapeHtml('<script>alert("x")</script>')).toBe(
      '&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;',
    )
  })
})
