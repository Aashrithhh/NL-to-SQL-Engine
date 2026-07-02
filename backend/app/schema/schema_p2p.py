"""
Procure-to-Pay (P2P) schema and business logic.

Tables: [Analytics].[Invoices], [Analytics].[Payments],
        [Analytics].[PurchaseOrders], [Analytics].[VendorMaster]

This module owns everything P2P: column allowlists, table descriptions, join
relationships, the FMP2P / P2PPVPO pattern flags, the column glossary, value
hints, and data-quality notes.  It is fully built out and is the established
default module.

The shared loading / prompt-building machinery lives in ``_common``; this file
provides the P2P-specific configuration and slices the shared data down to the
P2P tables.
"""

from __future__ import annotations

from app.schema import _common

MODULE = _common.MODULE_P2P
PLANNER_DB_LABEL = "Procure-to-Pay (P2P)"
# Live P2P flag columns follow the P2P<area><table><n> scheme (e.g. P2PFMIN261 on
# Invoices, P2PFMPY261 on Payments, P2PFMPO261 on PurchaseOrders, P2PACVA102 on
# VendorMaster), plus the legacy P2PPVPO* family on PurchaseOrders.
FLAG_PREFIX_PHRASE = "P2PFMIN/P2PFMPY/P2PFMPO/P2PPVPO and related P2P***"

# ---------------------------------------------------------------------------
# A.  Table definitions
# ---------------------------------------------------------------------------

TABLE_SHORT_NAMES: dict[str, str] = {
    "Invoices":       "Invoices",
    "Payments":       "Payments",
    "PurchaseOrders": "PurchaseOrders",
    "VendorMaster":   "VendorMaster",
}

_TABLES: set[str] = set(TABLE_SHORT_NAMES)

# ---------------------------------------------------------------------------
# B.  Standard (non-pattern) columns per table — introspected from the live DB
# ---------------------------------------------------------------------------
#
# Historically these allowlists were hand-curated from the Power BI / production
# column names (AmountExcl_OC, PO_Number, DatePay, PaymentStatus, FMP2P###).
# The live SIT ProjectDB renamed/restructured those columns, so the curated list
# no longer matched the database and every P2P query failed at execution with
# "Invalid column name". P2P is now data-driven from the live schema exactly like
# T&E and O2C: the allowlist is introspected into data/p2p-schema-columns.json
# (regenerate with scripts/regen_p2p_columns.py) and loaded here.
ALLOWED_COLUMNS_BY_TABLE: dict[str, frozenset[str]] = _common.load_table_columns(
    "p2p-schema-columns.json"
)

# Backward-compatible aliases: some callers/tests historically referenced the
# per-table column sets by these names.
INVOICES_COLUMNS: frozenset[str] = ALLOWED_COLUMNS_BY_TABLE.get("Invoices", frozenset())
PAYMENTS_COLUMNS: frozenset[str] = ALLOWED_COLUMNS_BY_TABLE.get("Payments", frozenset())
PURCHASE_ORDERS_COLUMNS: frozenset[str] = ALLOWED_COLUMNS_BY_TABLE.get("PurchaseOrders", frozenset())
VENDOR_MASTER_COLUMNS: frozenset[str] = ALLOWED_COLUMNS_BY_TABLE.get("VendorMaster", frozenset())

# ---------------------------------------------------------------------------
# C.  Pattern flags (FMP2P*, P2PPVPO*) — sliced from the shared CSV load
# ---------------------------------------------------------------------------

PATTERN_MANIFEST, PATTERN_LOOKUP = _common.slice_patterns(
    _common.ALL_PATTERN_MANIFEST, _common.ALL_PATTERN_LOOKUP, _TABLES
)

# ---------------------------------------------------------------------------
# C2.  Column glossary + value hints
# ---------------------------------------------------------------------------

_DICT_FILES: dict[str, tuple[str, str, str]] = {
    "Invoices":       ("dict-invoices.csv",       "TableName",  "ExplicitName"),
    "Payments":       ("dict-payments.csv",        "Table Name", "Column Name"),
    "PurchaseOrders": ("dict-purchaseorders.csv",  "TableName",  "ColumnName"),
    "VendorMaster":   ("dict-vendor.csv",          "Table Name", "ColumName"),
}

# Power BI column name -> actual SQL Server column name. Only differing entries.
#
# The live SIT ProjectDB uses the un-prefixed Power-BI-style names directly
# (PONumber, PODate, MaterialCode, DebitCreditIndicator, GLAccountDescription),
# so the historical Power-BI -> production renames (PO_Number, Debit/CreditIndicator)
# no longer apply: keeping them would map a dictionary column to a name that is
# NOT in the live allowlist, silently dropping the glossary entry. The glossary
# loader already filters to columns that exist in ALLOWED_COLUMNS_BY_TABLE, so an
# empty rename map lets each dictionary column fall back to its own (live) name.
_DICT_RENAME_MAP: dict[str, dict[str, str]] = {
    "Invoices": {},
    "Payments": {},
    "PurchaseOrders": {},
    "VendorMaster": {},
}

COLUMN_GLOSSARY: dict[str, list[dict[str, str]]] = _common.load_column_glossary(
    _DICT_FILES, _DICT_RENAME_MAP, ALLOWED_COLUMNS_BY_TABLE
)

VALUE_HINTS: dict = _common.slice_value_hints(_common.ALL_VALUE_HINTS_RAW, _TABLES)

# P2P uses the full set of data-quality notes (these are P2P-centric: document
# dates, PO↔Invoice join sparsity, ExcludeVendor handling, pattern-flag caveats).
DATA_AWARENESS_HINTS: list[str] = list(_common.ALL_DATA_AWARENESS)

# ---------------------------------------------------------------------------
# D.  Prompt fragments
# ---------------------------------------------------------------------------

TABLE_DESCRIPTIONS = """\
Available tables (all in [{catalog}].[{schema}]):

1. [Invoices]  – Invoice header/line records. Key cols: VendorNumber, VendorName, CompanyCode, \
SystemInvoiceNo, PhysicalInvoiceNo, FiscalYear, InvoiceType, InvoiceStatus, InvoiceDescription, \
DateDocumented, DateCaptured, PostingDate, DueDate, ScheduledPayDate, AmountExcl_RC, AmountIncl_RC, \
AmountVat_RC, TotalInvoiceAmountRC, AmountExcl_VC, VendorCurrency, PONumber, PaymentTerms, \
VendorCountry, VendorCategory, GLAccountDescription, IsDuplicateFlagged. \
Monetary amounts are reporting-currency (*_RC) or vendor-currency (*_VC); prefer *_RC for totals.
2. [Payments]  – Payment/disbursement records. Key cols: VendorNumber, VendorName, CompanyCode, \
SystemPaymentNo, SystemInvoiceNo, FiscalYear, PaymentDescription, PaymentRunDate, PaymentOrClearingDate, \
DateDocumented, PostingDate, AmountExcl_RC, AmountIncl_RC, AmountVat_RC, TotalInvoiceAmountRC, \
VendorCurrency, PaymentMethod, PayeeName, PayeeBankAccount, PayeeCountry, PaymentTerms, IsManualPayment. \
(There is no PaymentStatus column; use PaymentRunDate / PaymentOrClearingDate for payment timing.)
3. [PurchaseOrders]  – PO line items. Key cols: VendorNumber, VendorName, CompanyCode, PONumber, POLineNo, \
PODate, POStatus, POType, PODescription, MaterialCode, MaterialDescription, MaterialGroup, Quantity, \
PricePerUnit, PricePerUnitRC, AmountVC, AmountRC, TotalPOAmountRC, VendorCurrency, PORaisedBy, \
POApprovedBy, POApprovedOn, PODeliveryDueDate, PRNumber, PRDate, GRNNumber, GRNDate, GRNQuantity, Plant.
4. [VendorMaster]  – Vendor master data. Key cols: VendorNumber, VendorName, CompanyCode, VendorType, \
VendorCategory, VendorStatus, VendorCountry, VendorCountryName, CreatedDate, ActiveDate, InactiveDate, \
VendorTaxID, CurrencyCode, OneTimeFlag, DormantVendor, InvoicesAmount, PurchaseOrderAmount, PaymentsAmount.
"""

JOIN_KEYS = """\
Join relationships (P2P):
- Invoices.PONumber = PurchaseOrders.PONumber
- Invoices.SystemInvoiceNo = Payments.SystemInvoiceNo
- Invoices.VendorNumber = VendorMaster.VendorNumber
- Payments.VendorNumber = VendorMaster.VendorNumber
- PurchaseOrders.VendorNumber = VendorMaster.VendorNumber"""

JOIN_RULES: list[tuple[set[str], str]] = [
    ({"invoices", "purchaseorders"}, "Invoices.PONumber = PurchaseOrders.PONumber"),
    ({"invoices", "payments"}, "Invoices.SystemInvoiceNo = Payments.SystemInvoiceNo"),
    ({"invoices", "vendormaster"}, "Invoices.VendorNumber = VendorMaster.VendorNumber"),
    ({"payments", "vendormaster"}, "Payments.VendorNumber = VendorMaster.VendorNumber"),
    ({"purchaseorders", "vendormaster"}, "PurchaseOrders.VendorNumber = VendorMaster.VendorNumber"),
]
