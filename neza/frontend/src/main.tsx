import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import AuthGate from './components/AuthGate'
import { initTheme } from './lib/theme'
import './index.css'

// Apply the persisted theme before first paint to avoid a dark flash.
initTheme()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {/* The gate wraps the whole shell, so a locked dashboard opens no socket
        and fires no request: nothing gets as far as demanding a token. */}
    <AuthGate>
      <App />
    </AuthGate>
  </React.StrictMode>,
)