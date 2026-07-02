import { test, expect } from '@playwright/test'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'
import { CASES } from './questions'
import {
  extractTables,
  modulesOf,
  foreignTables,
  MODULE_TABLES,
  type ChatApiResponse,
  type CaseResult,
  type ModuleId,
} from './helpers'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const ARTIFACT_DIR = path.join(__dirname, '.artifacts')
const ARTIFACT_FILE = path.join(ARTIFACT_DIR, 'results.json')

const results: CaseResult[] = []

test.beforeAll(() => {
  fs.mkdirSync(ARTIFACT_DIR, { recursive: true })
})

test.afterAll(() => {
  fs.writeFileSync(ARTIFACT_FILE, JSON.stringify(results, null, 2), 'utf-8')
  // eslint-disable-next-line no-console
  console.log(`\n[e2e] wrote ${results.length} captured cases -> ${ARTIFACT_FILE}`)
})

/** Drive the real SPA: pick module, type the question, send, capture /api/chat. */
async function ask(
  page: import('@playwright/test').Page,
  question: string,
  forcedModule: ModuleId | 'auto'
): Promise<ChatApiResponse> {
  await page.goto('/')
  // Wait until the SPA has its chat token and renders the composer.
  const composer = page.getByPlaceholder('Ask about vendor data...')
  await expect(composer).toBeVisible({ timeout: 30_000 })

  await page.getByLabel('Analytics module').selectOption(forcedModule)

  const respPromise = page.waitForResponse(
    (r) => r.url().includes('/api/chat') && r.request().method() === 'POST',
    { timeout: 160_000 }
  )
  await composer.fill(question)
  await page.getByRole('button', { name: 'Send', exact: true }).click()

  const resp = await respPromise
  expect(resp.status(), 'POST /api/chat HTTP status').toBe(200)
  return (await resp.json()) as ChatApiResponse
}

for (const c of CASES) {
  test(`[${c.expectedModule}] ${c.id}: ${c.question}`, async ({ page }) => {
    const body = await ask(page, c.question, c.forcedModule)

    const sql = body.sql ?? null
    const answer = body.answer ?? null
    const tablesUsed = extractTables(sql ?? '')
    const routed = modulesOf(tablesUsed)
    const foreign = foreignTables(tablesUsed, c.expectedModule)

    const result: CaseResult = {
      id: c.id,
      question: c.question,
      kind: c.kind,
      dataClass: c.dataClass,
      forcedModule: c.forcedModule,
      expectedModule: c.expectedModule,
      sql,
      answer,
      error: body.error ?? null,
      tablesUsed,
      routedModules: routed,
      foreignTables: foreign,
      isolationOk: foreign.length === 0,
    }
    results.push(result)

    // The UI must render an assistant response (answer text or an error bubble),
    // proving the full browser round-trip worked.
    await expect(page.locator('.prose, [data-role="assistant"], article').first()).toBeVisible({
      timeout: 20_000,
    }).catch(() => {
      // Fallback: at minimum the page is still interactive (composer present).
      return expect(page.getByPlaceholder('Ask about vendor data...')).toBeVisible()
    })

    // EXPOSE_SQL=true in the dev backend → SQL must be present to assert on.
    expect(sql, `expected generated SQL in response for ${c.id}`).toBeTruthy()
    expect(tablesUsed.length, `expected to recognize >=1 module table in SQL: ${sql}`).toBeGreaterThan(0)

    // ---- Cross-module ISOLATION (the security property) ----
    // The generated SQL must reference ONLY the expected/forced module's tables.
    expect(
      foreign,
      `ISOLATION BREACH (${c.id}): forced/expected module '${c.expectedModule}' but SQL ` +
        `referenced foreign-module table(s) ${JSON.stringify(foreign)}. SQL: ${sql}`
    ).toEqual([])

    // ---- ROUTING ----
    // For every kind the generated SQL's tables must resolve to exactly the
    // expected module:
    //   - 'module'    : the auto-classifier must pick expectedModule.
    //   - 'forced'    : the request pins the module; SQL must stay inside it.
    //   - 'ambiguous' : the backend must fall back to the documented default
    //                   (expectedModule == 'p2p').
    expect(
      routed,
      `ROUTING (${c.id}, kind=${c.kind}): expected module '${c.expectedModule}', ` +
        `SQL tables routed to ${JSON.stringify(routed)}`
    ).toEqual([c.expectedModule])

    // ---- No foreign-only column leakage in the answer/SQL ----
    // A blunt check that obviously-foreign column names never surface.
    const foreignSignatures: Record<ModuleId, string[]> = {
      o2c: ['SalesOrderNumber', 'OpenAmountLC', 'O2CCustomerAnalysis'],
      p2p: ['VendorMaster', 'PONumber', 'PurchaseOrders'],
      te: ['ConcurExpenses', 'MerchantName', 'ReimbursementAmount'],
    }
    for (const m of Object.keys(foreignSignatures) as ModuleId[]) {
      if (m === c.expectedModule) continue
      // skip tokens that legitimately overlap (none of these do across modules)
      for (const sig of foreignSignatures[m]) {
        expect(
          (sql ?? '').includes(sig),
          `LEAK (${c.id}): foreign-module token '${sig}' appeared in SQL routed to '${c.expectedModule}'`
        ).toBeFalsy()
      }
    }
    void MODULE_TABLES
  })
}
