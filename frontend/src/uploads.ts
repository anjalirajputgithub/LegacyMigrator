import type { Language } from "./api"

export async function readZip(file: File) {
  if (!file.name.toLowerCase().endsWith('.zip')) throw new Error('Choose a .zip repository archive.')
  if (file.size > 1_000_000) throw new Error('ZIP archives must be 1 MB or smaller.')
  const bytes = new Uint8Array(await file.slice(0, 4).arrayBuffer())
  if (bytes[0] !== 80 || bytes[1] !== 75 || bytes[2] !== 3 || bytes[3] !== 4) {
    throw new Error('Choose a non-empty ZIP archive.')
  }
  return file
}

export async function validateSource(file: File): Promise<{ language: Language; source: string }> {
  const extension = file.name.split('.').at(-1)?.toLowerCase()
  const language = extension === 'py' ? 'python' : ['js', 'cjs', 'mjs'].includes(extension ?? '') ? 'javascript' : null
  if (!language) throw new Error('Choose a Python or JavaScript source file.')
  if (file.size > 200_000) throw new Error('Source must have at most 50,000 characters.')
  let source: string
  try {
    source = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
  } catch {
    throw new Error('Source files must contain UTF-8 text.')
  }
  if (!source.trim() || [...source].length > 50_000 || source.includes('\0')) {
    throw new Error('Choose a text file with 1–50,000 source characters.')
  }
  return { language, source }
}
