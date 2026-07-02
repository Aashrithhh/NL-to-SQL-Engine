import { render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { MessageBubble } from './MessageBubble'
import type { Message } from '../types'

describe('MessageBubble visualization blocks', () => {
  it('renders chart bar block label content', () => {
    const message: Message = {
      role: 'assistant',
      content: 'bar',
      presentation: {
        version: 1,
        blocks: [
          { type: 'narrative', text: 'Chart result' },
          {
            type: 'chart_bar',
            x_key: 'vendor',
            x_label: 'Vendor',
            row_count: 2,
            series: [{ key: 'amount', label: 'Amount', format: 'currency' }],
            bars: [
              { x: 'A', amount: 100 },
              { x: 'B', amount: 200 },
            ],
          },
        ],
      },
    }
    const { container } = render(<MessageBubble message={message} onExportAll={vi.fn()} />)
    expect(screen.getByText('Chart result')).toBeInTheDocument()
    const title = screen.getByText('Vendor vs Amount')
    expect(title).toBeInTheDocument()
    const chartBlock = title.closest('.mt-2')
    expect(chartBlock).not.toBeNull()
    const chartScope = chartBlock instanceof HTMLElement ? chartBlock : container
    expect(within(chartScope).getByRole('button', { name: 'Download chart' })).toBeInTheDocument()
  })

  it('renders timeline block label content', () => {
    const message: Message = {
      role: 'assistant',
      content: 'timeline',
      presentation: {
        version: 1,
        blocks: [
          {
            type: 'timeline',
            x_key: 'month',
            x_label: 'Month',
            row_count: 2,
            series: [{ key: 'spend', label: 'Spend', format: 'currency' }],
            points: [
              { x: '2025-01-01', spend: 10 },
              { x: '2025-02-01', spend: 20 },
            ],
          },
        ],
      },
    }
    const { container } = render(<MessageBubble message={message} onExportAll={vi.fn()} />)
    const title = screen.getByText('Timeline: Month vs Spend')
    expect(title).toBeInTheDocument()
    const chartBlock = title.closest('.mt-2')
    expect(chartBlock).not.toBeNull()
    const chartScope = chartBlock instanceof HTMLElement ? chartBlock : container
    expect(within(chartScope).getByRole('button', { name: 'Download chart' })).toBeInTheDocument()
  })
})
