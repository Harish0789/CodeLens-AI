// Monaco is bundled with the app (not fetched from a CDN) so the editor also
// works without an internet connection, e.g. during a classroom demo.
import * as monaco from 'monaco-editor'
import editorWorker from 'monaco-editor/editor/editor.worker?worker'
import tsWorker from 'monaco-editor/language/typescript/ts.worker?worker'
import { loader } from '@monaco-editor/react'

// JavaScript files are checked by Monaco's own language service, which lives in a second worker
self.MonacoEnvironment = {
  getWorker: (_id, label) => (label === 'typescript' || label === 'javascript' ? new tsWorker() : new editorWorker()),
}

monaco.editor.defineTheme('codelens', {
  base: 'vs-dark',
  inherit: true,
  rules: [
    { token: 'comment', foreground: '8a8078', fontStyle: 'italic' },
    { token: 'keyword', foreground: 'ff9d6b' },
    { token: 'string', foreground: 'e9c08a' },
    { token: 'number', foreground: 'b5e8a6' },
  ],
  colors: {
    'editor.background': '#1f1f1f',
    'editor.lineHighlightBackground': '#2a2a2a',
    'editorLineNumber.foreground': '#6b6560',
    'editorLineNumber.activeForeground': '#d8d0c9',
    'editorGutter.background': '#1f1f1f',
    'editorCursor.foreground': '#e8773d',
    'editor.selectionBackground': '#e8773d44',
  },
})

loader.config({ monaco })

export default monaco
