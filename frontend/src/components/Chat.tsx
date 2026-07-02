import { useState, useRef, useEffect } from 'react'
import { MessageList } from './MessageList'
import { ChatInput } from './ChatInput'
import type { Message, Presentation } from '../types'

/** Fixed PoC user id sent on every request (required by the API). */
const CHAT_USER_ID = 'local-spa-user'

const STORAGE_KEY_CONVERSATION = 'nl2sql_conversation_id'
const STORAGE_KEY_MODULE = 'nl2sql_module'

/** Analytics module selector. 'auto' lets the backend route semantically. */
type ModuleSelection = 'auto' | 'p2p' | 'te' | 'o2c'

const MODULE_OPTIONS: { value: ModuleSelection; label: string }[] = [
  { value: 'auto', label: 'Auto-route' },
  { value: 'p2p', label: 'Procure-to-Pay' },
  { value: 'te', label: 'Travel & Expense' },
  { value: 'o2c', label: 'Order-to-Cash' },
]

type ChatProps = {
  apiBaseUrl: string
  token: string
}

type ApiMessageRow = {
  role: string
  content: string
  presentation?: Presentation
  sql?: string
  error?: boolean
}

function mapRowToMessage(row: ApiMessageRow): Message | null {
  if (row.role !== 'user' && row.role !== 'assistant') return null
  return {
    role: row.role,
    content: row.content ?? '',
    presentation: row.presentation,
    sql: row.sql,
    error: row.error === true,
  }
}

export function Chat({ apiBaseUrl, token }: ChatProps) {
  const [messages, setMessages] = useState<Message[]>([])
  const [conversationId, setConversationId] = useState<string | null>(() =>
    typeof window !== 'undefined' ? localStorage.getItem(STORAGE_KEY_CONVERSATION) : null
  )
  const [loading, setLoading] = useState(false)
  // When the backend can't tell which client DB to use it returns
  // error_code CLIENT_CLARIFICATION_NEEDED. We stash the original analytics
  // question here so the user's next message (the client name) can be combined
  // with it — otherwise the original question is lost and the backend tries to
  // run the bare client name ("ProjectDB_1") as a query.
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null)
  const [module, setModule] = useState<ModuleSelection>(() => {
    if (typeof window === 'undefined') return 'auto'
    const stored = localStorage.getItem(STORAGE_KEY_MODULE)
    return stored === 'p2p' || stored === 'te' || stored === 'o2c' ? stored : 'auto'
  })
  const listRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    listRef.current?.scrollTo(0, listRef.current.scrollHeight)
  }, [messages])

  // Hydrate once on load when a thread id is already in storage (avoids racing POST append).
  useEffect(() => {
    const cid = typeof window !== 'undefined' ? localStorage.getItem(STORAGE_KEY_CONVERSATION) : null
    if (!cid || !token) return
    let cancelled = false
    ;(async () => {
      const base = apiBaseUrl || ''
      const url = new URL(`${base.replace(/\/$/, '')}/api/chat/messages`)
      url.searchParams.set('conversation_id', cid)
      url.searchParams.set('user_id', CHAT_USER_ID)
      const res = await fetch(url.toString(), {
        headers: { Authorization: `Bearer ${token}` },
      })
      if (!res.ok || cancelled) return
      const rows = (await res.json().catch(() => [])) as ApiMessageRow[]
      if (!Array.isArray(rows) || cancelled) return
      const next: Message[] = []
      for (const row of rows) {
        const m = mapRowToMessage(row)
        if (m) next.push(m)
      }
      setMessages(next)
    })()
    return () => {
      cancelled = true
    }
  }, [apiBaseUrl, token])

  const startNewChat = () => {
    setMessages([])
    setConversationId(null)
    setPendingQuestion(null)
    localStorage.removeItem(STORAGE_KEY_CONVERSATION)
  }

  const exportAll = async (exportToken: string) => {
    const url = `${apiBaseUrl || ''}/api/export/csv`
    const res = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({ token: exportToken }),
    })
    if (!res.ok) {
      let detail = `Export failed (${res.status})`
      try {
        const err = await res.json()
        if (typeof err?.detail === 'string') detail = err.detail
      } catch {
        // ignore parse failure
      }
      throw new Error(detail)
    }

    const blob = await res.blob()
    const disposition = res.headers.get('content-disposition') ?? ''
    const nameMatch = disposition.match(/filename=\"?([^\";]+)\"?/)
    const filename = nameMatch?.[1] ?? 'export.csv'
    const href = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = href
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(href)
  }

  const sendMessage = async (content: string) => {
    if (!content.trim() || loading) return
    const typed = content.trim()
    const userMessage: Message = { role: 'user', content: typed }
    setMessages((prev) => [...prev, userMessage])
    setLoading(true)
    // If we're answering a client-clarification prompt, re-send the ORIGINAL
    // question with the chosen client appended so the backend can both route to
    // the right DB and still answer the real question. The original question is
    // preserved across re-clarifications until the backend stops asking.
    const original = pendingQuestion ?? typed
    const outboundMessage = pendingQuestion
      ? `${pendingQuestion}\n\n(Use the client database named: ${typed})`
      : typed
    try {
      const url = `${apiBaseUrl || ''}/api/chat`
      const body: Record<string, unknown> = {
        message: outboundMessage,
        user_id: CHAT_USER_ID,
      }
      if (module !== 'auto') {
        body.module = module
      }
      if (conversationId) {
        body.conversation_id = conversationId
      }
      const res = await fetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(body),
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) {
        setPendingQuestion(null)
        const errMsg = data.detail ?? (typeof data.detail === 'string' ? data.detail : 'Request failed')
        setMessages((prev) => [
          ...prev,
          {
            role: 'assistant',
            content: `Error: ${res.status}. ${JSON.stringify(errMsg)}`,
            error: true,
          },
        ])
        return
      }
      // Track the client-clarification handshake: remember the original
      // question while the backend keeps asking which client to use, and clear
      // it once it answers (or asks something unrelated).
      if (data.error_code === 'CLIENT_CLARIFICATION_NEEDED') {
        setPendingQuestion(original)
      } else {
        setPendingQuestion(null)
      }
      const cid =
        typeof data.conversation_id === 'string' && data.conversation_id.length > 0
          ? data.conversation_id
          : null
      if (cid) {
        setConversationId(cid)
        localStorage.setItem(STORAGE_KEY_CONVERSATION, cid)
      }
      const answer = data.answer ?? data.error ?? 'No response.'
      const assistantMessage: Message = {
        role: 'assistant',
        content: answer,
        presentation: data.presentation ?? undefined,
        sql: data.sql ?? undefined,
        error: !!data.error,
      }
      setMessages((prev) => [...prev, assistantMessage])
    } catch (e) {
      setPendingQuestion(null)
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: `Network error: ${e instanceof Error ? e.message : String(e)}`,
          error: true,
        },
      ])
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="flex flex-col flex-1 min-h-0">
      <div className="flex items-center justify-between gap-3 px-4 pt-2 shrink-0">
        <label className="flex items-center gap-2 text-sm text-slate-400">
          <span>Module</span>
          <select
            value={module}
            onChange={(e) => {
              const next = e.target.value as ModuleSelection
              setModule(next)
              if (typeof window !== 'undefined') {
                if (next === 'auto') localStorage.removeItem(STORAGE_KEY_MODULE)
                else localStorage.setItem(STORAGE_KEY_MODULE, next)
              }
            }}
            className="bg-slate-800 border border-slate-700 rounded px-2 py-1 text-slate-100"
            aria-label="Analytics module"
          >
            {MODULE_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          onClick={startNewChat}
          className="text-sm text-slate-600 hover:text-slate-900 underline"
        >
          New chat
        </button>
      </div>
      <MessageList messages={messages} loading={loading} onExportAll={exportAll} ref={listRef} />
      <ChatInput onSend={sendMessage} disabled={loading} />
    </div>
  )
}
