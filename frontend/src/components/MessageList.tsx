import { forwardRef } from 'react'
import type { Message } from '../types'
import { MessageBubble } from './MessageBubble'

type MessageListProps = {
  messages: Message[]
  loading: boolean
  onExportAll: (token: string) => Promise<void>
}

export const MessageList = forwardRef<HTMLDivElement, MessageListProps>(
  function MessageList({ messages, loading, onExportAll }, ref) {
    return (
      <div ref={ref} className="flex-1 overflow-y-auto p-4 space-y-4">
        {messages.length === 0 && !loading && (
          <p className="text-slate-500 text-sm">Ask a question about vendor data. For example: &quot;How many vendors per country?&quot;</p>
        )}
        {messages.map((msg, i) => (
          <MessageBubble key={i} message={msg} onExportAll={onExportAll} />
        ))}
        {loading && (
          <div className="flex gap-2 items-center text-slate-400 text-sm">
            <span className="animate-pulse">Thinking...</span>
          </div>
        )}
      </div>
    )
  }
)
