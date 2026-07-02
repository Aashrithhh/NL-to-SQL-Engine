"""
Order-to-Cash (O2C) schema and business logic.

O2C is sourced from the curated ``O2C*`` tables in [Analytics]. There are four
canonical analytical facts plus five customer-attribute/context tables:

  Canonical facts
    • O2CCustomerAnalysis   – customer master / risk-analysis fact (one row per
      customer). Universal join hub via CustomerNumber.
    • O2COrderManagement    – sales-order fact (one row per order line). Keyed by
      SalesOrderNumber + CustomerNumber.
    • O2COrderFulfillment   – delivery + billing fact (deliveries, billing docs,
      invoices). Keyed by SalesOrderNumber / DeliveryNumber / BillingDocumentNumber.
    • O2CRevenueCollection  – receivables / cash-collection fact (open & cleared
      items). Keyed by CustomerNumber / BillingDocumentNumber / AccountingDocumentNumber.

  Customer-attribute / context tables (all keyed by CustomerNumber)
    • O2CCustomerAddress, O2CCustomerCreditLimit, O2CCustomerEmail,
      O2CCustomerPhone, O2CCustomerSalesArea.

Column allowlists are introspected from the live database (O2COrderManagement
alone has 229 columns) and stored in ``data/o2c-schema-columns.json`` —
regenerate that file with ``scripts/regen_o2c_columns.py`` if the schema changes.

==========================================================================
VERIFIED, EVIDENCE-BASED FACTS (validated against the live database)
==========================================================================
1. All nine O2C tables are CURRENTLY EMPTY (0 rows) and carry NO declared
   PK/FK constraints. Relationships below are therefore NOT enforced by the
   database; they were verified from column metadata and from the
   ``DM.SAPO2CMapping*`` / ``Pattern.O2C*`` stored-procedure JOIN clauses.
2. The legacy ``FMO2C###`` pattern-flag columns referenced by patterns-export.csv
   (against the non-existent ``Analytics.SalesOrder`` / ``Analytics.SalesReceipt``)
   DO NOT exist in the deployed tables. The flag columns that ARE present use the
   ``O2C<area><table><n>`` scheme (e.g. O2CFMOM215, O2CFMOF233, O2CFMRC242,
   O2CFMCA256, O2CACOM101, O2CSTOM990). See ``sanitize_o2c_patterns`` for how the
   legacy flag references are scrubbed so the generator never emits a column that
   does not exist.

INCOMPLETE (intentionally not fabricated):
  • COLUMN_GLOSSARY — no curated per-column descriptions (there is no dict-*.csv
    for the O2C tables, and the tables are empty so no values can be sampled).
  • VALUE_HINTS — no categorical value domains / aliases can be evidenced while
    the tables hold no rows.
These gaps mean an O2C prompt is thinner than a P2P one; filling them (a curated
dictionary + sampled value domains once data lands) is future work.
"""

from __future__ import annotations

from typing import Any

from app.schema import _common

MODULE = _common.MODULE_O2C
PLANNER_DB_LABEL = "Order-to-Cash (O2C)"
FLAG_PREFIX_PHRASE = "O2C (e.g. O2CFMOM, O2CFMOF, O2CFMRC, O2CFMCA)"

# Canonical fact tables.
PRIMARY_TABLE = "O2CCustomerAnalysis"

# ---------------------------------------------------------------------------
# A.  Table definitions + column allowlists (introspected from the live DB)
# ---------------------------------------------------------------------------

# {table_name: frozenset(columns)} loaded from data/o2c-schema-columns.json.
ALLOWED_COLUMNS_BY_TABLE: dict[str, frozenset[str]] = _common.load_table_columns(
    "o2c-schema-columns.json"
)

# Short name == real object name (so 3-part names resolve directly).
TABLE_SHORT_NAMES: dict[str, str] = {name: name for name in ALLOWED_COLUMNS_BY_TABLE}

_TABLES: set[str] = set(TABLE_SHORT_NAMES)

# ---------------------------------------------------------------------------
# C.  Pattern flags — sliced from the shared CSV load, then SANITIZED.
#
#     The CSV buckets FMO2C* "Orders" patterns onto O2COrderManagement and
#     FMO2C* "Payments" patterns onto O2CRevenueCollection (see
#     _common.BASE_TABLE_TO_SHORT). Those entries carry rich, human-readable
#     descriptions of the O2C risk tests, which are valuable PLANNER context.
#     However their operational fields reference legacy columns
#     (``[FMO2C###]``, ``ORDERAMOUNT(LOCALCURRENCY)``, ``PAYMENTAMOUNT``,
#     ``i.OrderNumber`` …) that DO NOT exist in the deployed tables. We scrub
#     those references so the SQL generator is never handed a column that does
#     not exist; only the description / KRI / risk-entity context survives.
# ---------------------------------------------------------------------------

# Operational lookup fields that name a concrete (legacy, now-absent) column and
# must therefore be cleared for O2C patterns.
_LEGACY_COLUMN_FIELDS = (
    "test_condition",
    "parameters",
    "amount_field",
    "risk_entity_column",
    "transaction_field",
)


def sanitize_o2c_patterns(
    lookup: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Strip legacy (non-existent) column references from O2C pattern entries.

    The descriptive fields (description, kri, risk_entity, sub_module, prefix,
    table_short, base_table, risk_score, is_duplicate_test) are preserved for
    planner / generator context; the column-bearing operational fields are
    blanked because the legacy ``FMO2C###`` flag columns and ``ORDERAMOUNT`` /
    ``PAYMENTAMOUNT`` amount fields are not present in the current O2C tables.
    """
    sanitized: dict[str, dict[str, Any]] = {}
    for pid, entry in lookup.items():
        clean = dict(entry)
        for field in _LEGACY_COLUMN_FIELDS:
            if field in clean:
                clean[field] = ""
        clean["legacy_flag_scrubbed"] = True
        sanitized[pid] = clean
    return sanitized


_RAW_MANIFEST, _RAW_LOOKUP = _common.slice_patterns(
    _common.ALL_PATTERN_MANIFEST, _common.ALL_PATTERN_LOOKUP, _TABLES
)

# Manifest (planner context) keeps the condensed descriptions as-is — it carries
# no column references. The operational lookup (generator context) is sanitized.
PATTERN_MANIFEST: dict[str, dict[str, str]] = _RAW_MANIFEST
PATTERN_LOOKUP: dict[str, dict[str, Any]] = sanitize_o2c_patterns(_RAW_LOOKUP)

# ---------------------------------------------------------------------------
# C2.  Column glossary + value hints  —  INCOMPLETE (see module docstring)
# ---------------------------------------------------------------------------

# INCOMPLETE: no dict-*.csv exists for the O2C tables, so no curated glossary.
COLUMN_GLOSSARY: dict[str, list[dict[str, str]]] = {}

# INCOMPLETE: tables are empty, so no categorical value domains can be evidenced.
VALUE_HINTS: dict = {}

# Generic, module-agnostic pattern-flag notes...
_GENERIC_FLAG_NOTES = [
    h for h in _common.ALL_DATA_AWARENESS
    if "pattern flag" in h.lower()
]
# ...plus O2C-specific data-quality notes grounded in the verified live schema.
DATA_AWARENESS_HINTS: list[str] = [
    "DATA STATE: the O2C tables are newly provisioned and currently hold NO rows. "
    "Generate correct, executable SQL, but expect empty result sets — do not "
    "invent figures, and phrase summaries so they remain accurate when zero rows "
    "are returned.",
    "Date range: this is a historical audit dataset, not live operational data. Do "
    "NOT use GETDATE(), CURRENT_TIMESTAMP, or current-date logic. When the user "
    "says 'recent', 'this year', etc., anchor to the latest date in the relevant "
    "table (e.g. (SELECT MAX(OrderDate) FROM [Analytics].[O2COrderManagement])) or "
    "omit the date filter and note the range in the summary.",
    "Currency suffixes: amount columns carry a currency-scope suffix — *CC is the "
    "customer/company-code currency, *LC the local currency, *RC the reporting "
    "currency. For cross-currency totals prefer the *RC amounts (e.g. AmountRC, "
    "BillingAmountRC, TotalOrderManagementAmountRC).",
    "CustomerNumber is the universal join key: it links O2CCustomerAnalysis (the "
    "customer hub) to O2COrderManagement, O2COrderFulfillment, O2CRevenueCollection "
    "and every customer-attribute table. SalesOrderNumber links O2COrderManagement "
    "to O2COrderFulfillment. These relationships are NOT enforced by DB constraints "
    "(no PK/FK) — they were verified from the ETL/pattern stored procedures.",
    "O2CCustomerAnalysis is the canonical customer fact; O2COrderManagement = sales "
    "orders, O2COrderFulfillment = deliveries + billing, O2CRevenueCollection = "
    "receivables/cash collection. The *_Stage and *ArchivedAlerts tables are ETL "
    "buffers and are NOT exposed — answer from the curated tables above.",
    "Pattern/risk flags use the O2C<area><table><n> naming (e.g. O2CFMOM215 on "
    "OrderManagement, O2CFMRC242 on RevenueCollection). The legacy FMO2C### flags "
    "from older documentation do NOT exist in these tables — never reference them.",
] + _GENERIC_FLAG_NOTES

# ---------------------------------------------------------------------------
# D.  Prompt fragments
# ---------------------------------------------------------------------------

TABLE_DESCRIPTIONS = """\
Available tables (all in [{catalog}].[{schema}]):

1. [O2CCustomerAnalysis]  – CANONICAL customer master / risk-analysis fact (one row \
per customer). Key cols: CustomerNumber, CustomerName, CustomerName1, CustomerName2, \
CompanyCode, CurrencyCode, TaxNumber, PaymentTerms, OrderManagementAmount, \
OrderFulfillmentAmount, RevenueCollectionsAmount, CustomerFromHighRiskCountries, \
WhiteListedCustomerFlag, CreationDate, LastAlertCreatedDate. Join hub via CustomerNumber.
2. [O2COrderManagement]  – Sales-order fact (one row per order line). Key cols: \
SalesOrderNumber, CustomerNumber, CompanyCode, CustomerPO, CustomerPODate, OrderDate, \
MaterialNumber, OrderedQuantity, ConfirmedQuantity, NetPrice, AmountCC, AmountRC, \
TotalOrderManagementAmountCC, TotalOrderManagementAmountRC, DiscountAmountCC, \
CustomerCurrency, RequestedDeliveryDate, ConfirmedDeliveryDate, DeliveryBlock, BillingBlock.
3. [O2COrderFulfillment]  – Delivery + billing fact. Key cols: CustomerNumber, \
SalesOrderNumber, DeliveryNumber, DeliveryItem, DeliveryDate, GoodsIssueDate, \
BillingDocumentNumber, BillingItem, BillingType, InvoiceNumber, InvoiceDate, \
AccountingDocumentNumber, MaterialNumber, DeliveredQuantity, BilledQuantity, \
BillingAmountCC, BillingAmountRC, ReturnedQuantity, ReturnedAmount, CompanyCode.
4. [O2CRevenueCollection]  – Receivables / cash-collection fact (open & cleared items). \
Key cols: CustomerNumber, AccountingDocumentNumber, BillingDocumentNumber, BillingType, \
InvoiceDate, DocumentDate, PostingDate, BaselineDate, DueDate, ClearingDate, AmountCC, \
AmountLC, AmountRC, OpenAmountLC, ClearedAmountLC, PaymentMethod, PaymentTerms, \
IsManualPayment, PostingKey, CompanyCode.
5. [O2CCustomerAddress]  – Customer addresses. Key cols: CustomerNumber, CustomerName, \
AddressType, Line1, City, State, Country, Zip, CompanyCode.
6. [O2CCustomerCreditLimit]  – Customer credit master. Key cols: CustomerNumber, \
CreditControlArea, CreditLimit, CreditExposure, ReceivablesAmount, RiskCategory, CreditGroup.
7. [O2CCustomerEmail]  – Customer email contacts. Key cols: CustomerNumber, CompanyCode, \
CustomerEmailType, CustomerEmailAddress.
8. [O2CCustomerPhone]  – Customer phone contacts. Key cols: CustomerNumber, CompanyCode, \
CustomerPhoneType, CustomerPhoneNumber.
9. [O2CCustomerSalesArea]  – Customer sales-area assignments. Key cols: CustomerNumber, \
SalesOrg, DistributionChannel, Division, CustomerClassification, SalesOffice, SalesGroup, \
SalesBlock, DeliveryBlock, BillingBlock.
"""

JOIN_KEYS = """\
Join relationships (O2C). NOTE: the O2C tables have NO declared PK/FK constraints;
these keys were verified from column metadata and the ETL / pattern stored
procedures (DM.SAPO2CMapping*, Pattern.O2C*), not from the schema.

Verified (confirmed in stored-procedure JOIN clauses):
- O2CCustomerAnalysis.CustomerNumber = O2COrderManagement.CustomerNumber
- O2CCustomerAnalysis.CustomerNumber = O2COrderFulfillment.CustomerNumber
- O2CCustomerAnalysis.CustomerNumber = O2CRevenueCollection.CustomerNumber
- O2COrderManagement.SalesOrderNumber = O2COrderFulfillment.SalesOrderNumber
- O2CCustomerAnalysis.CustomerNumber = O2CCustomer{Address,CreditLimit,Email,Phone,SalesArea}.CustomerNumber

Inferred (shared business keys present in both tables; NOT seen in a proc JOIN —
use with care):
- O2COrderFulfillment.BillingDocumentNumber = O2CRevenueCollection.BillingDocumentNumber
- O2COrderFulfillment.AccountingDocumentNumber = O2CRevenueCollection.AccountingDocumentNumber

O2CCustomerAnalysis is the central hub; join out to the order / fulfillment /
collection / attribute tables on CustomerNumber, and chain orders to fulfillment
on SalesOrderNumber."""

# (required_table_pair, join_expression). Only emitted when BOTH tables are in play.
JOIN_RULES: list[tuple[set[str], str]] = [
    # --- Verified (stored-procedure confirmed) ---
    ({"o2ccustomeranalysis", "o2cordermanagement"},
     "O2CCustomerAnalysis.CustomerNumber = O2COrderManagement.CustomerNumber"),
    ({"o2ccustomeranalysis", "o2corderfulfillment"},
     "O2CCustomerAnalysis.CustomerNumber = O2COrderFulfillment.CustomerNumber"),
    ({"o2ccustomeranalysis", "o2crevenuecollection"},
     "O2CCustomerAnalysis.CustomerNumber = O2CRevenueCollection.CustomerNumber"),
    ({"o2cordermanagement", "o2corderfulfillment"},
     "O2COrderManagement.SalesOrderNumber = O2COrderFulfillment.SalesOrderNumber"),
    ({"o2cordermanagement", "o2crevenuecollection"},
     "O2COrderManagement.CustomerNumber = O2CRevenueCollection.CustomerNumber"),
    ({"o2ccustomeranalysis", "o2ccustomeraddress"},
     "O2CCustomerAnalysis.CustomerNumber = O2CCustomerAddress.CustomerNumber"),
    ({"o2ccustomeranalysis", "o2ccustomercreditlimit"},
     "O2CCustomerAnalysis.CustomerNumber = O2CCustomerCreditLimit.CustomerNumber"),
    ({"o2ccustomeranalysis", "o2ccustomeremail"},
     "O2CCustomerAnalysis.CustomerNumber = O2CCustomerEmail.CustomerNumber"),
    ({"o2ccustomeranalysis", "o2ccustomerphone"},
     "O2CCustomerAnalysis.CustomerNumber = O2CCustomerPhone.CustomerNumber"),
    ({"o2ccustomeranalysis", "o2ccustomersalesarea"},
     "O2CCustomerAnalysis.CustomerNumber = O2CCustomerSalesArea.CustomerNumber"),
    # --- Inferred (shared key, not proc-confirmed) ---
    ({"o2corderfulfillment", "o2crevenuecollection"},
     "O2COrderFulfillment.BillingDocumentNumber = O2CRevenueCollection.BillingDocumentNumber "
     "(inferred: shared business key, no FK)"),
]
