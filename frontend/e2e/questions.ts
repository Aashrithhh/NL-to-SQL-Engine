import * as fs from 'node:fs'
import * as path from 'node:path'
import { fileURLToPath } from 'node:url'
import type { ModuleId } from './helpers'

/**
 * E2E question matrix — SINGLE SOURCE OF TRUTH.
 *
 * The matrix is loaded directly from the backend master matrix
 * (backend/tests/eval/cases.json) so the Playwright UI suite, the static
 * routing/validation eval, and the live DB-accuracy harness all exercise the
 * EXACT same questions. Only cases flagged `ui: true` are driven through the SPA.
 *
 * `kind`:
 *   - 'module'    : module-specific question; module='auto' -> the classifier must
 *                   route it to `expectedModule`.
 *   - 'forced'    : the UI pins `forcedModule`; routing is fixed by the request and
 *                   the generated SQL must stay inside that module.
 *   - 'ambiguous' : genuinely cross-domain wording; with module='auto' the backend
 *                   must fall back to the documented default (P2P), so
 *                   `expectedModule` is 'p2p'.
 *
 * `dataClass`:
 *   - 'live'   : real ProjectDB rows.
 *   - 'seeded' : O2C tables are empty in the live DB and are populated by
 *                backend/_verify/seed_o2c.py; routing/isolation/SQL hold regardless
 *                of data, and deterministic DB accuracy for O2C is verified against
 *                the seeded rows by the Python harness.
 */
export interface E2ECase {
  id: string
  question: string
  forcedModule: ModuleId | 'auto'
  expectedModule: ModuleId
  kind: 'module' | 'forced' | 'ambiguous'
  dataClass: 'live' | 'seeded'
}

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const CASES_PATH = path.resolve(__dirname, '../../backend/tests/eval/cases.json')

interface RawCase {
  id: string
  question: string
  kind: 'module' | 'forced' | 'ambiguous'
  expected_module: ModuleId
  forced_module?: ModuleId | 'auto'
  data_class: 'live' | 'seeded'
  ui?: boolean
}

const raw = JSON.parse(fs.readFileSync(CASES_PATH, 'utf-8')) as { cases: RawCase[] }

export const CASES: E2ECase[] = raw.cases
  .filter((c) => c.ui)
  .map((c) => ({
    id: c.id,
    question: c.question,
    forcedModule: (c.forced_module ?? 'auto') as ModuleId | 'auto',
    expectedModule: c.expected_module,
    kind: c.kind,
    dataClass: c.data_class,
  }))
