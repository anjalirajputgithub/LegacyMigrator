import { describe, expect, it } from 'vitest'
import { errorDetail, terminal } from '../src/api'
import { readZip, validateSource } from '../src/uploads'
import { retainEvent, statusTone } from '../src/job-events'

describe('upload and result contracts', () => {
  it('validates ZIP signatures and rejects disguised APKs and oversized uploads', async () => {
    await expect(readZip(new File([new Uint8Array([80, 75, 3, 4])], 'repo.zip'))).resolves.toBeInstanceOf(File)
    await expect(readZip(new File(['hello'], 'repo.zip'))).rejects.toThrow('ZIP')
    await expect(readZip(new File([new Uint8Array(1000001)], 'repo.zip'))).rejects.toThrow('1 MB')
    await expect(readZip(new File([new Uint8Array([80, 75, 3, 4])], 'app.apk'))).rejects.toThrow('.zip')
  })

  it('limits source files and infers only supported languages', async () => {
    await expect(validateSource(new File(['print(1)'], 'hello.py'))).resolves.toEqual({ language: 'python', source: 'print(1)' })
    await expect(validateSource(new File(['code'], 'hello.exe'))).rejects.toThrow('Python or JavaScript')
  })

  it('keeps partial and failed verification distinct from successful execution', () => {
    expect(terminal('completed')).toBe(true)
    expect(statusTone('partial')).toBe('attention')
    expect(statusTone('regression_detected')).toBe('bad')
    expect(statusTone('verified_on_tested_behaviour')).toBe('good')
    expect(errorDetail([{ loc: ['body', 'code'], msg: 'Field required' }], 'fallback')).toBe('code: Field required')
  })

  it('deduplicates server replay IDs and keeps the newest events', () => {
    const event = { stage: 'file', state: 'running' as const, at: 5 }
    const first = retainEvent([], '10', event)
    expect(retainEvent(first, '10', event)).toBe(first)
    expect(retainEvent(first, '11', event)).toHaveLength(2)
  })
})
