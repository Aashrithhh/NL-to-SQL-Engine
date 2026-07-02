export type FormatKind = 'text' | 'currency' | 'percentage' | 'integer' | 'decimal' | 'date'

export type NarrativeBlock = {
  type: 'narrative'
  text: string
}

export type KpiBlock = {
  type: 'kpi'
  label: string
  value: unknown
  display: string
  format: FormatKind
}

export type ListBlock = {
  type: 'list'
  title?: string
  items: string[]
}

export type TableColumn = {
  key: string
  label: string
  format: FormatKind
}

export type TableCell = {
  raw: unknown
  display: string
}

export type TableBlock = {
  type: 'table'
  columns: TableColumn[]
  rows: Record<string, TableCell>[]
  row_count: number
  truncated: boolean
  export?: {
    can_export_all: boolean
    has_more: boolean
    preview_count: number
    preview_limit: number
    export_token: string
  }
}

export type ChartSeries = {
  key: string
  label: string
  format: FormatKind
}

export type ChartBarBlock = {
  type: 'chart_bar'
  x_key: string
  x_label: string
  series: ChartSeries[]
  bars: Record<string, number | string | null>[]
  row_count: number
}

export type TimelineBlock = {
  type: 'timeline'
  x_key: string
  x_label: string
  series: ChartSeries[]
  points: Record<string, number | string | null>[]
  row_count: number
}

export type PresentationBlock = NarrativeBlock | KpiBlock | ListBlock | TableBlock | ChartBarBlock | TimelineBlock

export type Presentation = {
  version: 1
  blocks: PresentationBlock[]
}

export type Message = {
  role: 'user' | 'assistant'
  content: string
  presentation?: Presentation
  sql?: string
  error?: boolean
}
