import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Database, FolderOpen } from 'lucide-react'
import { message, post } from './api'
import { ErrorNotice, Loading, PageTitle, Stat } from './components'
import { validateSource } from './uploads'

type IndexResult = { repo_id: string; files_indexed: number; chunks_indexed: number }

export function ContextPage() {
  const [repoId, setRepoId] = useState('')
  const [files, setFiles] = useState<File[]>([])
  const submit = useMutation({
    mutationFn: async () => {
      if (!files.length) throw new Error('Choose at least one source file.')
      if (files.length > 500 || files.reduce((total, file) => total + file.size, 0) > 1_500_000) {
        throw new Error('Choose up to 500 files totaling no more than 1.5 MB.')
      }
      if (new Set(files.map((file) => file.name)).size !== files.length) throw new Error('File names must be unique.')
      const source = await Promise.all(files.map(async (file) => ({ path: file.name, content: (await validateSource(file)).source })))
      return post<IndexResult>('/index', { repo_id: repoId.trim(), files: source })
    },
  })
  return <>
    <PageTitle title="Repository context" description="Index related Python or JavaScript files to provide context for single-file migrations." />
    {submit.isError && <ErrorNotice>{message(submit.error)}</ErrorNotice>}
    <section className="panel narrow-panel">
      <div className="panel-header"><div><h2>Index source files</h2><p>Use the same repository ID in the migration workbench.</p></div></div>
      <form onSubmit={(event) => { event.preventDefault(); submit.mutate() }}>
        <div className="panel-body evidence-stack">
          <label className="field">Repository ID<input required maxLength={128} placeholder="e.g. billing-service" value={repoId} onChange={(event) => setRepoId(event.target.value)} disabled={submit.isPending} /></label>
          <label className="field file-field"><span className="inline"><FolderOpen size={17} /> Source files</span><input type="file" accept=".py,.js,.cjs,.mjs" multiple disabled={submit.isPending}
            onChange={(event) => setFiles(Array.from(event.target.files ?? []))} /></label>
          {!!files.length && <ul className="compact-list">{files.map((file, index) => <li key={file.name + index}><code>{file.name}</code></li>)}</ul>}
          {submit.isPending && <Loading>Indexing files…</Loading>}
          {submit.data && <div className="stat-grid two"><Stat title="Files indexed" value={submit.data.files_indexed} /><Stat title="Chunks indexed" value={submit.data.chunks_indexed} /></div>}
        </div>
        <div className="panel-actions"><button className="button primary" disabled={submit.isPending || !files.length || !repoId.trim()}><Database size={16} /> Index files</button></div>
      </form>
    </section>
  </>
}
