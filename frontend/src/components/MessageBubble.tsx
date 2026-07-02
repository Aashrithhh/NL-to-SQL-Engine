import { useRef, useState } from 'react'
import { toPng } from 'html-to-image'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import type { ChartBarBlock, Message, PresentationBlock, TableBlock, TimelineBlock } from '../types'

type MessageBubbleProps = {
  message: Message
  onExportAll: (token: string) => Promise<void>
}

function formatChartTick(value: unknown): string {
  if (value === null || value === undefined) return '-'
  if (typeof value === 'number' && Number.isFinite(value)) return value.toLocaleString()
  return String(value)
}

function slugifyFilePart(text: string): string {
  const out = text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
  return out || 'chart'
}

async function downloadElementAsPng(node: HTMLElement, filenameBase: string): Promise<void> {
  const dataUrl = await toPng(node, {
    cacheBust: true,
    pixelRatio: 2,
    backgroundColor: '#0f172a',
  })
  const link = document.createElement('a')
  link.href = dataUrl
  link.download = `${slugifyFilePart(filenameBase)}.png`
  document.body.appendChild(link)
  link.click()
  link.remove()
}

function TableView({ block, onExportAll }: { block: TableBlock; onExportAll: (token: string) => Promise<void> }) {
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState<string | null>(null)

  const handleExport = async () => {
    const token = block.export?.export_token
    if (!token || exporting) return
    setExportError(null)
    setExporting(true)
    try {
      await onExportAll(token)
    } catch (e) {
      setExportError(e instanceof Error ? e.message : 'Export failed')
    } finally {
      setExporting(false)
    }
  }

  return (
    <div className="mt-2 overflow-x-auto rounded border border-slate-700">
      <table className="min-w-full text-xs">
        <thead className="bg-slate-900/80">
          <tr>
            {block.columns.map((c) => (
              <th key={c.key} className="px-3 py-2 text-left font-semibold text-slate-300 whitespace-nowrap">
                {c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {block.rows.map((row, idx) => (
            <tr key={idx} className="border-t border-slate-700">
              {block.columns.map((c) => (
                <td key={c.key} className="px-3 py-2 text-slate-200 whitespace-nowrap">
                  {row[c.key]?.display ?? '-'}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {(block.truncated || block.export?.can_export_all) && (
        <div className="px-3 py-2 text-[11px] text-slate-400 border-t border-slate-700 flex items-center justify-between gap-3">
          <span>
            Showing first {block.rows.length} of {block.row_count} rows.
            {block.export?.has_more ? ' More rows are available for export.' : ''}
          </span>
          {block.export?.can_export_all && block.export.export_token && (
            <button
              type="button"
              onClick={handleExport}
              disabled={exporting}
              className="px-2 py-0.5 rounded border border-slate-600 text-slate-300 hover:bg-slate-700 disabled:opacity-60 disabled:cursor-not-allowed"
            >
              {exporting ? 'Exporting...' : 'Export all CSV'}
            </button>
          )}
        </div>
      )}
      {exportError && <div className="px-3 py-2 text-[11px] text-red-300 border-t border-slate-700">{exportError}</div>}
    </div>
  )
}

function BarChartView({ block }: { block: ChartBarBlock }) {
  const colors = ['#38bdf8', '#34d399', '#f59e0b']
  const chartRef = useRef<HTMLDivElement>(null)
  const [downloading, setDownloading] = useState(false)
  const [downloadError, setDownloadError] = useState<string | null>(null)

  const handleDownload = async () => {
    if (downloading) return
    if (!chartRef.current) {
      setDownloadError('Chart is not ready yet')
      return
    }
    setDownloadError(null)
    setDownloading(true)
    try {
      await downloadElementAsPng(chartRef.current, `${block.type}_${block.x_label}`)
    } catch (e) {
      setDownloadError(e instanceof Error ? e.message : 'Failed to download chart')
    } finally {
      setDownloading(false)
    }
  }

  return (
    <div className="mt-2 rounded border border-slate-700 bg-slate-900/40 p-2">
      <div className="mb-2 flex items-center justify-between gap-3">
        <div className="text-xs text-slate-300">
          {block.x_label} vs {block.series.map((s) => s.label).join(', ')}
        </div>
        <button
          type="button"
          onClick={handleDownload}
          disabled={downloading}
          className="px-2 py-1 rounded border border-slate-600 text-xs text-slate-200 hover:bg-slate-700 disabled:opacity-60 disabled:cursor-not-allowed"
        >
          {downloading ? 'Downloading...' : 'Download chart'}
        </button>
      </div>
      <div ref={chartRef} className="h-72 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={block.bars} margin={{ top: 12, right: 16, left: 0, bottom: 20 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
            <XAxis dataKey="x" tick={{ fill: '#cbd5e1', fontSize: 11 }} angle={-20} textAnchor="end" interval={0} height={52} />
            <YAxis tick={{ fill: '#cbd5e1', fontSize: 11 }} tickFormatter={formatChartTick} />
            <Tooltip
              contentStyle={{ backgroundColor: '#0f172a', border: '1px solid #334155', color: '#e2e8f0' }}
              formatter={(value) => formatChartTick(value)}
            />
            <Legend wrapperStyle={{ color: '#cbd5e1', fontSize: 12 }} />
            {block.series.map((series, idx) => (
              <Bar key={series.key} dataKey={series.key} name={series.label} fill={colors[idx % colors.length]} radius={[4, 4, 0, 0]} />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </div>
      {downloadError && <div className="mt-2 text-[11px] text-red-300">{downloadError}</div>}
    </div>
  )
}

function TimelineView({ block }: { block: TimelineBlock }) {
  const colors = ['#a78bfa', '#22d3ee', '#f472b6']
  const chartRef = useRef<HTMLDivElement>(null)
  const [downloading, setDownloading] = useState(false)
  const [downloadError, setDownloadError] = useState<string | null>(null)

  const handleDownload = async () => {
    if (downloading) return
    if (!chartRef.current) {
      setDownloadError('Chart is not ready yet')
      return
    }
    setDownloadError(null)
    setDownloading(true)
    try {
      await downloadElementAsPng(chartRef.current, `${block.type}_${block.x_label}`)
    } catch (e) {
      setDownloadError(e instanceof Error ? e.message : 'Failed to download chart')
    } finally {
      setDownloading(false)
    }
  }

  return (
    <div className="mt-2 rounded border border-slate-700 bg-slate-900/40 p-2">
      <div className="mb-2 flex items-center justify-between gap-3">
        <div className="text-xs text-slate-300">
          Timeline: {block.x_label} vs {block.series.map((s) => s.label).join(', ')}
        </div>
        <button
          type="button"
          onClick={handleDownload}
          disabled={downloading}
          className="px-2 py-1 rounded border border-slate-600 text-xs text-slate-200 hover:bg-slate-700 disabled:opacity-60 disabled:cursor-not-allowed"
        >
          {downloading ? 'Downloading...' : 'Download chart'}
        </button>
      </div>
      <div ref={chartRef} className="h-72 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={block.points} margin={{ top: 12, right: 16, left: 0, bottom: 20 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#334155" />
            <XAxis dataKey="x" tick={{ fill: '#cbd5e1', fontSize: 11 }} angle={-20} textAnchor="end" interval={0} height={52} />
            <YAxis tick={{ fill: '#cbd5e1', fontSize: 11 }} tickFormatter={formatChartTick} />
            <Tooltip
              contentStyle={{ backgroundColor: '#0f172a', border: '1px solid #334155', color: '#e2e8f0' }}
              formatter={(value) => formatChartTick(value)}
            />
            <Legend wrapperStyle={{ color: '#cbd5e1', fontSize: 12 }} />
            {block.series.map((series, idx) => (
              <Line
                key={series.key}
                type="monotone"
                dataKey={series.key}
                name={series.label}
                stroke={colors[idx % colors.length]}
                strokeWidth={2}
                dot={{ r: 2 }}
                activeDot={{ r: 4 }}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
      {downloadError && <div className="mt-2 text-[11px] text-red-300">{downloadError}</div>}
    </div>
  )
}

function BlockView({ block, onExportAll }: { block: PresentationBlock; onExportAll: (token: string) => Promise<void> }) {
  if (block.type === 'narrative') {
    return <p className="text-sm text-slate-200">{block.text}</p>
  }
  if (block.type === 'kpi') {
    return (
      <div className="rounded border border-slate-700 bg-slate-900/60 px-3 py-2">
        <div className="text-[11px] uppercase tracking-wide text-slate-400">{block.label}</div>
        <div className="text-lg font-semibold text-slate-100">{block.display}</div>
      </div>
    )
  }
  if (block.type === 'list') {
    return (
      <div className="text-sm">
        {block.title && <div className="mb-1 text-slate-300 font-medium">{block.title}</div>}
        <ul className="list-disc pl-5 space-y-1 text-slate-200">
          {block.items.map((item, idx) => (
            <li key={idx}>{item}</li>
          ))}
        </ul>
      </div>
    )
  }
  if (block.type === 'chart_bar') {
    return <BarChartView block={block} />
  }
  if (block.type === 'timeline') {
    return <TimelineView block={block} />
  }
  if (block.type === 'table') {
    return <TableView block={block} onExportAll={onExportAll} />
  }
  return null
}

function PresentationView({ message, onExportAll }: { message: Message; onExportAll: (token: string) => Promise<void> }) {
  const blocks = message.presentation?.blocks ?? []
  if (blocks.length === 0) {
    return (
      <div className="prose prose-invert prose-sm max-w-none">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{message.content}</ReactMarkdown>
      </div>
    )
  }
  return (
    <div className="space-y-2">
      {blocks.map((block, idx) => (
        <BlockView key={idx} block={block} onExportAll={onExportAll} />
      ))}
    </div>
  )
}

function SqlPanel({ sql }: { sql: string }) {
  const [open, setOpen] = useState(false)
  const [copied, setCopied] = useState(false)

  const handleCopy = async (e: React.MouseEvent) => {
    e.stopPropagation()
    try {
      await navigator.clipboard.writeText(sql)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      /* clipboard unavailable */
    }
  }

  return (
    <div className="mt-2 border-t border-slate-700 pt-1.5">
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        className="flex items-center gap-1.5 text-xs text-slate-400 hover:text-slate-200 transition-colors cursor-pointer"
      >
        <svg
          className={`w-3 h-3 transition-transform ${open ? 'rotate-90' : ''}`}
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
          strokeWidth={2}
        >
          <path strokeLinecap="round" strokeLinejoin="round" d="M9 5l7 7-7 7" />
        </svg>
        <span>SQL Query</span>
      </button>

      {open && (
        <div className="relative mt-1.5 rounded bg-slate-900 border border-slate-700">
          <button
            type="button"
            onClick={handleCopy}
            className="absolute top-1.5 right-1.5 px-2 py-0.5 rounded text-[10px] font-medium bg-slate-700 hover:bg-slate-600 text-slate-300 transition-colors cursor-pointer"
          >
            {copied ? 'Copied!' : 'Copy'}
          </button>
          <pre className="p-3 pr-16 text-xs text-slate-300 overflow-x-auto whitespace-pre-wrap break-words leading-relaxed">
            {sql}
          </pre>
        </div>
      )}
    </div>
  )
}

export function MessageBubble({ message, onExportAll }: MessageBubbleProps) {
  const isUser = message.role === 'user'
  return (
    <div className={`flex ${isUser ? 'justify-end' : 'justify-start'}`}>
      <div
        className={`max-w-[85%] rounded-lg px-4 py-2.5 ${
          isUser
            ? 'bg-slate-700 text-slate-100'
            : message.error
              ? 'bg-red-900/30 text-red-200'
              : 'bg-slate-800 text-slate-200'
        }`}
      >
        {isUser ? (
          <p className="whitespace-pre-wrap">{message.content}</p>
        ) : (
          <>
            <PresentationView message={message} onExportAll={onExportAll} />
            {message.sql && <SqlPanel sql={message.sql} />}
          </>
        )}
      </div>
    </div>
  )
}
