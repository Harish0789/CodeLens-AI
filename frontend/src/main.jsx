import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './monaco-setup.js'
import './index.css'
import App from './App.jsx'
import { AppProvider } from './store.jsx'

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <AppProvider>
      <App />
    </AppProvider>
  </StrictMode>,
)
