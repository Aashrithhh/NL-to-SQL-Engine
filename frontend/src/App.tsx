import { useEffect, useState } from 'react'
import { Chat } from './components/Chat'

function App() {
  const builtToken = (import.meta.env.VITE_JWT as string | undefined) ?? ''
  const apiBase = (import.meta.env.VITE_API_URL as string | undefined) ?? ''
  const [token, setToken] = useState<string | null>(null)
  const [bootstrapped, setBootstrapped] = useState(false)

  useEffect(() => {
    if (builtToken.trim()) {
      setToken(builtToken.trim())
      setBootstrapped(true)
      return
    }
    const url = `${apiBase}/api/chat-client-config`
    fetch(url)
      .then((r) => {
        if (!r.ok) {
          return { jwt: '' }
        }
        return r.json()
      })
      .then((d: { jwt?: string }) => setToken((d?.jwt ?? '').trim()))
      .catch(() => setToken(''))
      .finally(() => setBootstrapped(true))
  }, [builtToken, apiBase])

  if (!bootstrapped) {
    return (
      <div className="min-h-screen bg-slate-950 text-slate-100 flex items-center justify-center">
        <p className="text-slate-500">Loading…</p>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex flex-col">
      <header className="border-b border-slate-700 px-4 py-3 flex items-center justify-between gap-4">
        <h1 className="text-lg font-semibold">Vendor Data Chat</h1>
      </header>
      <main className="flex-1 flex flex-col max-w-4xl w-full mx-auto">
        {token ? (
          <Chat apiBaseUrl={apiBase} token={token} />
        ) : (
          <div className="flex-1 flex items-center justify-center text-slate-500 px-4 text-center text-sm">
            <p>
              No chat token available. Set <code className="text-slate-400">VITE_JWT</code> at Docker
              build (see <code className="text-slate-400">azure.yaml</code> buildArgs) and/or set{' '}
              <code className="text-slate-400">VITE_JWT</code> in your azd env so it is deployed as{' '}
              <code className="text-slate-400">CHAT_CLIENT_JWT</code> on the container, then run{' '}
              <code className="text-slate-400">azd provision</code> and redeploy.
            </p>
          </div>
        )}
      </main>
    </div>
  )
}

export default App
