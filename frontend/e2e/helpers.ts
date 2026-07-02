/**
 * Shared helpers for the module-routing / isolation E2E suite.
 *
 * The canonical table->module mapping below mirrors the backend schema package
 * (schema_p2p / schema_te / schema_o2c TABLE_SHORT_NAMES). Keep in sync if the
 * schema modules change. Routing and isolation are inferred from the ACTUAL
 * tables the generator referenced in the returned SQL — the strongest available
 * proof that a module-scoped query never reached another module's data.
 */

export type ModuleId = 'p2p' | 'te' | 'o2c'

export const MODULE_TABLES: Record<ModuleId, string[]> = {
  p2p: ['invoices', 'payments', 'purchaseorders', 'vendormaster'],
  te: [
    'concurexpenses',
    'concuremployeemaster',
    'concurexpenseattendeeassociation',
    'vw_tneexpenses',
    'vw_tneexpenseskri',
    'vw_tneexpensespatterndescription',
    'vw_tneexpensespatternsunpivot',
    'vw_tneworkplan_expenses',
    'concurexpenses_stage',
    'concurexpensesarchivedalerts',
    'concuremployeemaster_stage',
    'concuremployeeaddress_stage',
  ],
  o2c: [
    'o2ccustomeranalysis',
    'o2cordermanagement',
    'o2corderfulfillment',
    'o2crevenuecollection',
    'o2ccustomeraddress',
    'o2ccustomercreditlimit',
    'o2ccustomeremail',
    'o2ccustomerphone',
    'o2ccustomersalesarea',
  ],
}

const TABLE_TO_MODULE: Record<string, ModuleId> = Object.fromEntries(
  (Object.entries(MODULE_TABLES) as [ModuleId, string[]][]).flatMap(([m, ts]) =>
    ts.map((t) => [t, m] as [string, ModuleId])
  )
)

/** Extract referenced table short-names (lower-cased) from a generated SQL string. */
export function extractTables(sql: string): string[] {
  if (!sql) return []
  const found = new Set<string>()
  // [Catalog].[Schema].[Table]  or  [Schema].[Table]  or bare Schema.Table
  const bracketed = /\[[^\]]+\]\.\[[^\]]+\](?:\.\[([^\]]+)\])?/g
  // Capture the LAST bracketed segment of any 2-/3-part name.
  const threePart = /\[[^\]]+\]\.\[[^\]]+\]\.\[([^\]]+)\]/g
  const twoPart = /\[[A-Za-z0-9_]+\]\.\[([^\]]+)\]/g
  let m: RegExpExecArray | null
  while ((m = threePart.exec(sql))) found.add(m[1].toLowerCase())
  while ((m = twoPart.exec(sql))) found.add(m[1].toLowerCase())
  void bracketed
  // Only keep names we actually know as module tables (ignore CTE/alias noise).
  return [...found].filter((t) => t in TABLE_TO_MODULE)
}

/** Which modules do these tables belong to? */
export function modulesOf(tables: string[]): ModuleId[] {
  const set = new Set<ModuleId>()
  for (const t of tables) if (TABLE_TO_MODULE[t]) set.add(TABLE_TO_MODULE[t])
  return [...set]
}

/** Tables in the SQL that do NOT belong to the given module (isolation breach). */
export function foreignTables(tables: string[], module: ModuleId): string[] {
  const own = new Set(MODULE_TABLES[module])
  return tables.filter((t) => !own.has(t))
}

export interface ChatApiResponse {
  answer?: string | null
  sql?: string | null
  error?: string | null
  error_code?: string | null
  presentation?: unknown
}

export interface CaseResult {
  id: string
  question: string
  kind: 'module' | 'forced' | 'ambiguous'
  dataClass: 'live' | 'seeded'
  forcedModule: ModuleId | 'auto'
  expectedModule: ModuleId
  sql: string | null
  answer: string | null
  error: string | null
  tablesUsed: string[]
  routedModules: ModuleId[]
  foreignTables: string[]
  isolationOk: boolean
}
