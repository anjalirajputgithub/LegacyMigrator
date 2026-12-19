import Monaco, { DiffEditor, loader } from '@monaco-editor/react'
import * as monaco from 'monaco-editor/esm/vs/editor/editor.api'
import EditorWorker from 'monaco-editor/esm/vs/editor/editor.worker?worker'
import 'monaco-editor/esm/vs/basic-languages/python/python.contribution'
import 'monaco-editor/esm/vs/basic-languages/javascript/javascript.contribution'
import type { Language } from './api'
import { Loading } from './components'

self.MonacoEnvironment = { getWorker: () => new EditorWorker() }
loader.config({ monaco })

const editorOptions: monaco.editor.IStandaloneEditorConstructionOptions = {
  automaticLayout: true,
  fontFamily: "'IBM Plex Mono', monospace",
  fontSize: 13,
  lineHeight: 22,
  minimap: { enabled: false },
  overviewRulerLanes: 0,
  scrollBeyondLastLine: false,
  padding: { top: 15, bottom: 12 },
  wordWrap: 'on',
  glyphMargin: false,
  lineNumbersMinChars: 3,
  tabSize: 4,
  fixedOverflowWidgets: true,
  accessibilitySupport: 'auto',
  tabFocusMode: true,
}

export function Editor({ value, onChange, language, name, readOnly = false, height = '370px' }: {
  value: string; onChange?: (value: string) => void; language: Language; name: string; readOnly?: boolean; height?: string
}) {
  return <div className="code-editor">
    <Monaco value={value} onChange={(text) => onChange?.(text ?? '')} language={language} theme="vs-dark"
      height={height} options={{ ...editorOptions, ariaLabel: name, readOnly }} loading={<Loading>Loading editor…</Loading>} />
  </div>
}

export function CodeDiff({ original, modified, language }: { original: string; modified: string; language: Language }) {
  return <div className="code-editor">
    <DiffEditor original={original} modified={modified} language={language} theme="vs-dark" height="440px"
      options={{ ...editorOptions, originalAriaLabel: 'Original source', modifiedAriaLabel: 'Migrated source',
        renderSideBySide: true, useInlineViewWhenSpaceIsLimited: true, readOnly: true, originalEditable: false }}
      loading={<Loading>Loading comparison…</Loading>} />
  </div>
}
