import { test, expect } from '@playwright/test'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const ARTIFACT_DIR = path.join(__dirname, '.artifacts')
const ARTIFACT_FILE = path.join(ARTIFACT_DIR, 'client-divergence-results.json')

// Same metric asked against each client (AUTO MODE, no row_id). Post-divergence
// the answers must differ between ProjectDB and ProjectDB_1.
const CASES = [
  { id: 'vendors-pdb', metric: 'vendors', catalog: 'ProjectDB', question: 'In ProjectDB, how many vendors are in the vendor master?' },
  { id: 'vendors-pdb1', metric: 'vendors', catalog: 'ProjectDB_1', question: 'In ProjectDB_1, how many vendors are in the vendor master?' },
  { id: 'invoices-pdb', metric: 'invoices', catalog: 'ProjectDB', question: 'How many invoices are there in ProjectDB?' },
  { id: 'invoices-pdb1', metric: 'invoices', catalog: 'ProjectDB_1', question: 'How many invoices are there in ProjectDB_1?' },
  { id: 'concur-pdb', metric: 'concur', catalog: 'ProjectDB', question: 'In ProjectDB, how many Concur expense records are there?' },
  { id: 'concur-pdb1', metric: 'concur', catalog: 'ProjectDB_1', question: 'In ProjectDB_1, how many Concur expense records are there?' },
]

interface Cap {
  id: string; metric: string; catalog: string; question: string
  answer: string | null; sql: string | null; catalogInSql: string | null
}
const results: Cap[] = []

function catalogOf(sql: string | null): string | null {
  if (!sql) return null
  const m = /\[([A-Za-z0-9_]+)\]\.\[[A-Za-z0-9_]+\]\.\[/.exec(sql)
  return m ? m[1] : null
}

test.beforeAll(() => fs.mkdirSync(ARTIFACT_DIR, { recursive: true }))
test.afterAll(() => {
  fs.writeFileSync(ARTIFACT_FILE, JSON.stringify(results, null, 2), 'utf-8')
  // eslint-disable-next-line no-console
  console.log(`\n[e2e] wrote ${results.length} cases -> ${ARTIFACT_FILE}`)
})

for (const c of CASES) {
  test(`${c.id}: ${c.question}`, async ({ page }) => {
    await page.goto('/')
    const composer = page.getByPlaceholder('Ask about vendor data...')
    await expect(composer).toBeVisible({ timeout: 30_000 })
    await page.getByLabel('Analytics module').selectOption('auto')

    const respPromise = page.waitForResponse(
      (r) => r.url().includes('/api/chat') && r.request().method() === 'POST',
      { timeout: 160_000 }
    )
    await composer.fill(c.question)
    await page.getByRole('button', { name: 'Send', exact: true }).click()
    const resp = await respPromise
    const body = (await resp.json()) as Record<string, unknown>
    const sql = (body.sql as string) ?? null

    results.push({
      id: c.id, metric: c.metric, catalog: c.catalog, question: c.question,
      answer: (body.answer as string) ?? null, sql, catalogInSql: catalogOf(sql),
    })

    expect(resp.status()).toBe(200)
    expect(sql, 'expected SQL').toBeTruthy()
    expect(catalogOf(sql), `expected catalog ${c.catalog}`).toBe(c.catalog)
  })
}
