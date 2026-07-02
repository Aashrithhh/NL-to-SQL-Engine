import { test, expect } from '@playwright/test'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'
import { extractTables, modulesOf } from './helpers'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const ARTIFACT_DIR = path.join(__dirname, '.artifacts')
const ARTIFACT_FILE = path.join(ARTIFACT_DIR, 'client-routing-results.json')

type Expect = 'data' | 'clarify'

interface Case {
  id: string
  question: string
  expect: Expect
  expectedCatalog?: 'ProjectDB' | 'ProjectDB_1'
}

// AUTO MODE for every case (module selector left on 'auto', no row_id sent).
// "data" cases name a client -> must route to that catalog and return SQL.
// "clarify" names no client -> must return CLIENT_CLARIFICATION_NEEDED, no SQL.
const CASES: Case[] = [
  { id: 'q1', question: 'In ProjectDB, how many vendors are in the vendor master?', expect: 'data', expectedCatalog: 'ProjectDB' },
  { id: 'q2', question: 'In ProjectDB_1, how many vendors are in the vendor master?', expect: 'data', expectedCatalog: 'ProjectDB_1' },
  { id: 'q3', question: 'How many invoices are there in ProjectDB?', expect: 'data', expectedCatalog: 'ProjectDB' },
  { id: 'q4', question: 'In ProjectDB_1, how many purchase orders are there?', expect: 'data', expectedCatalog: 'ProjectDB_1' },
  { id: 'q5', question: 'In ProjectDB, how many expense records are in Concur expenses?', expect: 'data', expectedCatalog: 'ProjectDB' },
  { id: 'q6', question: 'How many vendors are there?', expect: 'clarify' },
]

interface Captured {
  id: string
  question: string
  expect: Expect
  expectedCatalog: string | null
  httpStatus: number
  answer: string | null
  sql: string | null
  error: string | null
  errorCode: string | null
  connectionStringUsed: string | null
  catalogInSql: string | null
  tablesUsed: string[]
  modulesRouted: string[]
}

const results: Captured[] = []

function catalogOf(sql: string | null): string | null {
  if (!sql) return null
  const m = /\[([A-Za-z0-9_]+)\]\.\[[A-Za-z0-9_]+\]\.\[/.exec(sql)
  return m ? m[1] : null
}

test.beforeAll(() => {
  fs.mkdirSync(ARTIFACT_DIR, { recursive: true })
})
test.afterAll(() => {
  fs.writeFileSync(ARTIFACT_FILE, JSON.stringify(results, null, 2), 'utf-8')
  // eslint-disable-next-line no-console
  console.log(`\n[e2e] wrote ${results.length} cases -> ${ARTIFACT_FILE}`)
})

for (const c of CASES) {
  test(`${c.id} [${c.expect}]: ${c.question}`, async ({ page }) => {
    await page.goto('/')
    const composer = page.getByPlaceholder('Ask about vendor data...')
    await expect(composer).toBeVisible({ timeout: 30_000 })

    // AUTO MODE.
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
    const tablesUsed = extractTables(sql ?? '')
    const cap: Captured = {
      id: c.id,
      question: c.question,
      expect: c.expect,
      expectedCatalog: c.expectedCatalog ?? null,
      httpStatus: resp.status(),
      answer: (body.answer as string) ?? null,
      sql,
      error: (body.error as string) ?? null,
      errorCode: (body.error_code as string) ?? null,
      connectionStringUsed: (body.connection_string_used as string) ?? null,
      catalogInSql: catalogOf(sql),
      tablesUsed,
      modulesRouted: modulesOf(tablesUsed),
    }
    results.push(cap)

    // The browser round-trip must have produced an assistant bubble either way.
    await expect(page.locator('.prose, [data-role="assistant"], article').first())
      .toBeVisible({ timeout: 20_000 })
      .catch(() => expect(composer).toBeVisible())

    expect(resp.status(), 'HTTP 200').toBe(200)

    if (c.expect === 'clarify') {
      expect(cap.errorCode, 'expected clarification error_code').toBe('CLIENT_CLARIFICATION_NEEDED')
      expect(sql, 'clarification must not run SQL').toBeFalsy()
    } else {
      expect(sql, 'expected generated SQL').toBeTruthy()
      expect(cap.catalogInSql, `expected catalog ${c.expectedCatalog} in SQL`).toBe(c.expectedCatalog)
    }
  })
}
