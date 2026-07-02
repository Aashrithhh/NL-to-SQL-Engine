"""
Travel & Expense (T&E) schema and business logic.

T&E is sourced from the SAP Concur tables/views in [Analytics]. The canonical
fact table is **ConcurExpenses** (one row per expense line, ~65K rows). The
module also exposes the employee master, the attendee association, the curated
reporting view, the pattern/risk views, and the staging/archive tables so NL
questions can be answered whenever the information exists in any of them.

Column allowlists are introspected from the live database (ConcurExpenses alone
has 470 columns) and stored in ``data/te-schema-columns.json`` — regenerate that
file from ``INFORMATION_SCHEMA.COLUMNS`` if the schema changes.

Still INCOMPLETE (intentionally not fabricated):
  • COLUMN_GLOSSARY — no curated per-column descriptions/type hints for T&E yet
    (there is no dict-*.csv for the Concur tables). The full column allowlist is
    available, but the generator prompt has no human-readable column glossary.
  • VALUE_HINTS — no categorical value domains / aliases authored for T&E yet.
These gaps mean a T&E prompt is thinner than a P2P one; filling them is future work.
"""

from __future__ import annotations

from app.schema import _common

MODULE = _common.MODULE_TE
PLANNER_DB_LABEL = "Travel & Expense (T&E)"
FLAG_PREFIX_PHRASE = "FMTE"

# Canonical fact table — the default target for most T&E questions.
PRIMARY_TABLE = "ConcurExpenses"

# ---------------------------------------------------------------------------
# A.  Table definitions + column allowlists (introspected from the live DB)
# ---------------------------------------------------------------------------

# {table_name: frozenset(columns)} loaded from data/te-schema-columns.json.
ALLOWED_COLUMNS_BY_TABLE: dict[str, frozenset[str]] = _common.load_table_columns(
    "te-schema-columns.json"
)

# Short name == real object name (so 3-part names resolve directly).
TABLE_SHORT_NAMES: dict[str, str] = {name: name for name in ALLOWED_COLUMNS_BY_TABLE}

_TABLES: set[str] = set(TABLE_SHORT_NAMES)

# Backward-compatible alias: some callers/tests historically referenced the
# expense column set by this name.
EXPENSES_COLUMNS: frozenset[str] = ALLOWED_COLUMNS_BY_TABLE.get(PRIMARY_TABLE, frozenset())

# ---------------------------------------------------------------------------
# C.  Pattern flags (FMTE*) — sliced from the shared CSV load.
#     FMTE patterns are bucketed onto ConcurExpenses (see _common.BASE_TABLE_TO_SHORT).
# ---------------------------------------------------------------------------

PATTERN_MANIFEST, PATTERN_LOOKUP = _common.slice_patterns(
    _common.ALL_PATTERN_MANIFEST, _common.ALL_PATTERN_LOOKUP, _TABLES
)

# ---------------------------------------------------------------------------
# C2.  Column glossary + value hints  —  INCOMPLETE (see module docstring)
# ---------------------------------------------------------------------------

# INCOMPLETE: no dict-*.csv exists for the Concur tables, so no curated glossary.
COLUMN_GLOSSARY: dict[str, list[dict[str, str]]] = {}

# INCOMPLETE: no categorical value domains / aliases authored for T&E yet.
VALUE_HINTS: dict = {}

# Generic, module-agnostic pattern-flag notes (they explicitly mention FMTE)...
_GENERIC_FLAG_NOTES = [
    h for h in _common.ALL_DATA_AWARENESS
    if "pattern flag" in h.lower() or "FMTE" in h
]
# ...plus T&E-specific data-quality notes grounded in the real ConcurExpenses schema.
DATA_AWARENESS_HINTS: list[str] = [
    "Date range: this is a historical audit dataset. Do NOT use GETDATE(), "
    "CURRENT_TIMESTAMP, or current-date logic. When the user says 'recent', "
    "'this year', 'this quarter', etc., anchor to the latest date in the data "
    "(e.g. (SELECT MAX(TransactionDate) FROM [Analytics].[ConcurExpenses])) or "
    "omit the date filter and note the range in the summary.",
    "Amount columns: TransactionAmount is in the transaction currency; "
    "TransactionAmountRC is in the reporting currency. For cross-currency totals "
    "prefer the *RC (reporting-currency) amounts (e.g. TransactionAmountRC, "
    "ApprovedAmountRC). ReimbursementAmount is what is paid back to the employee.",
    "ConcurExpenses is the canonical line-level fact table. The *_Stage and "
    "*ArchivedAlerts tables are ETL staging / archive buffers and are often empty "
    "— prefer ConcurExpenses unless the question is explicitly about staging.",
] + _GENERIC_FLAG_NOTES

# ---------------------------------------------------------------------------
# D.  Prompt fragments
# ---------------------------------------------------------------------------

TABLE_DESCRIPTIONS = """\
Available tables (all in [{catalog}].[{schema}]):

1. [ConcurExpenses]  – CANONICAL T&E fact table (one row per expense line). Key cols: \
EmployeeNumber, EmployeeName, EmployeeCountry, ExpenseType, ExpenseTypeGroup, MerchantName, \
TransactionAmount, TransactionAmountRC, TransactionCurrency, ReportingCurrency, TransactionDate, \
ActualExpenseDate, ReportName, ReportID, PaymentType, PaymentMethod, PolicyName, ApprovalStatus, \
PaymentStatus, ApprovedAmount, ReimbursementAmount, IsPersonalExpense, Approver.
2. [ConcurEmployeeMaster]  – Employee / cardholder master. Key cols: EmployeeNumber, EmployeeName, \
Department, JobTitle, JobGrade, EmployeeStatus, EmployeeCountry, EmployeeDivision, Costcenter, DefaultPolicy.
3. [ConcurExpenseAttendeeAssociation]  – Attendees linked to an expense (meals/events). Key cols: \
ExpenseID, AttendeeName, AttendeeID, AttendeeEmployeeID, Participants.
4. [VW_TNEExpenses]  – Curated T&E reporting view over expenses (risk/pattern-enriched). Use for \
report-style questions; same grain as ConcurExpenses.
5. [VW_TNEExpensesPatternsUnpivot]  – One row per (expense, triggered PatternID). Key cols: Spt_RowId, PatternID.
6. [VW_TNEExpensespatterndescription]  – PatternID -> PatternDescription lookup.
7. [VW_TNEExpensesKRI]  – PatternID -> KRI (key risk indicator) lookup.
8. [VW_TNEWorkPlan_Expenses]  – T&E work-plan / case view over expenses.
9. [ConcurExpenses_Stage]  – ETL staging buffer for expenses (usually empty; prefer ConcurExpenses).
10. [ConcurExpensesArchivedAlerts]  – Archived expense risk alerts.
11. [ConcurEmployeeMaster_Stage]  – ETL staging buffer for employee master.
12. [ConcurEmployeeAddress_Stage]  – ETL staging buffer for employee addresses.
"""

JOIN_KEYS = """\
Join relationships (T&E):
- ConcurExpenses.EmployeeNumber = ConcurEmployeeMaster.EmployeeNumber
- ConcurExpenseAttendeeAssociation.ExpenseID = ConcurExpenses.TransactionNumber
- VW_TNEExpensesPatternsUnpivot.Spt_RowId = ConcurExpenses.SPT_RowID
- VW_TNEExpensesPatternsUnpivot.PatternID = VW_TNEExpensespatterndescription.PatternID (pattern metadata)
ConcurExpenses is the central table; join out to the master / attendee / pattern views as needed."""

JOIN_RULES: list[tuple[set[str], str]] = [
    ({"concurexpenses", "concuremployeemaster"},
     "ConcurExpenses.EmployeeNumber = ConcurEmployeeMaster.EmployeeNumber"),
    ({"concurexpenses", "concurexpenseattendeeassociation"},
     "ConcurExpenseAttendeeAssociation.ExpenseID = ConcurExpenses.TransactionNumber"),
    ({"concurexpenses", "vw_tneexpensespatternsunpivot"},
     "VW_TNEExpensesPatternsUnpivot.Spt_RowId = ConcurExpenses.SPT_RowID"),
    ({"vw_tneexpensespatternsunpivot", "vw_tneexpensespatterndescription"},
     "VW_TNEExpensesPatternsUnpivot.PatternID = VW_TNEExpensespatterndescription.PatternID"),
]
