import { useState } from 'react'
import { Download, X } from 'lucide-react'
import { checkRelease, releases } from '../updates.js'

export default function Updates({ version }) {
  const [open, setOpen] = useState(false)
  const [result, setResult] = useState(null)

  async function check() {
    setOpen(true)
    setResult({ busy: true })
    try { setResult(await checkRelease(version)) }
    catch { setResult({ error: true }) }
  }

  return (
    <div style={{ position: 'relative' }} onKeyDown={e => { if (e.key === 'Escape') setOpen(false) }}>
      <button className="btn sm" title="Check for updates on GitHub" aria-label="Check for updates"
        aria-expanded={open} onClick={check} disabled={result?.busy}>
        <Download size={16} /><span className="update-label">Check for updates</span>
      </button>
      {open && <div className="update-menu" role="status">
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <b>CodeLens AI v{version}</b>
          <button className="icon-btn" aria-label="Close updates" onClick={() => setOpen(false)}><X size={16} /></button>
        </div>
        {result.busy ? 'Checking GitHub…' : result.error ? 'Could not check GitHub. Try again later.'
          : !result.newer ? 'You’re up to date.'
          : result.href ? <>
            <a className="btn primary" href={result.href} referrerPolicy="no-referrer">Download {result.tag} · Windows x64</a>
            <div>Save your work, stop CodeLens, extract the new ZIP into a fresh folder and open start.bat. Keep the old folder for your data.</div>
          </> : <div>{result.tag} is available. Check the release page for downloads.</div>}
        <a href={releases} target="_blank" rel="noreferrer">All releases and source code ↗</a>
      </div>}
    </div>
  )
}
