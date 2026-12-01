"""v1 schema, verbatim from TECH-SPEC 附錄 A (schema_version 1).

Used to build synthetic fixtures and to know which columns existed before the
migration.  Do not "improve" this DDL: it must match production v1 exactly.
"""

from __future__ import annotations

V1_TABLE_DDL: dict[str, str] = {
    "accounts": """
CREATE TABLE accounts (
  account_key TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  currency TEXT NOT NULL DEFAULT 'TWD',
  account_type TEXT NOT NULL,
  is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
  is_debt INTEGER NOT NULL DEFAULT 0 CHECK (is_debt IN (0, 1)),
  default_transaction_side TEXT,
  obsidian_link TEXT,
  notes TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  bucket TEXT NOT NULL DEFAULT 'living' CHECK (bucket IN ('living','investment','liability','bridge','unknown')),
  CHECK (account_type IN ('cash','debt','credit_card','investment','receivable','payable','other'))
);
""",
    "account_aliases": """
CREATE TABLE account_aliases (
  alias TEXT PRIMARY KEY,
  account_key TEXT NOT NULL REFERENCES accounts(account_key) ON UPDATE CASCADE ON DELETE RESTRICT,
  created_at TEXT NOT NULL
);
""",
    "categories": """
CREATE TABLE categories (
  category_key TEXT PRIMARY KEY,
  display_name TEXT NOT NULL,
  parent_category TEXT REFERENCES categories(category_key) ON UPDATE CASCADE ON DELETE SET NULL,
  is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
  budget_monthly REAL,
  typical_use TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
""",
    "transactions": """
CREATE TABLE transactions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  idempotency_key TEXT NOT NULL UNIQUE,
  timestamp TEXT NOT NULL,
  date TEXT NOT NULL,
  time TEXT NOT NULL,
  transaction_type TEXT NOT NULL CHECK (transaction_type IN ('expense','income','transfer','credit_card_payment','investment_settlement','adjustment','loan_interest_payment','loan_principal_repayment')),
  account_key TEXT NOT NULL REFERENCES accounts(account_key) ON UPDATE CASCADE ON DELETE RESTRICT,
  amount REAL NOT NULL,
  signed_amount REAL NOT NULL,
  currency TEXT NOT NULL DEFAULT 'TWD',
  category_key TEXT REFERENCES categories(category_key) ON UPDATE CASCADE ON DELETE SET NULL,
  merchant TEXT,
  note TEXT,
  client TEXT,
  source TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'confirmed',
  data_quality TEXT NOT NULL DEFAULT 'user_entered',
  raw_event_id INTEGER REFERENCES raw_events(id) ON UPDATE CASCADE ON DELETE SET NULL,
  legacy_md_path TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
""",
    "raw_events": """
CREATE TABLE raw_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  received_at TEXT NOT NULL,
  source TEXT NOT NULL,
  event_type TEXT NOT NULL,
  idempotency_key TEXT,
  payload_json TEXT NOT NULL,
  status TEXT NOT NULL,
  error TEXT,
  created_at TEXT NOT NULL
);
""",
    "balance_snapshots": """
CREATE TABLE balance_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_date TEXT NOT NULL,
  snapshot_time TEXT NOT NULL,
  account_key TEXT NOT NULL REFERENCES accounts(account_key) ON UPDATE CASCADE ON DELETE RESTRICT,
  balance REAL NOT NULL,
  currency TEXT NOT NULL DEFAULT 'TWD',
  source TEXT NOT NULL,
  note TEXT,
  raw_event_id INTEGER REFERENCES raw_events(id) ON UPDATE CASCADE ON DELETE SET NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(snapshot_date, account_key)
);
""",
    "loans": """
CREATE TABLE loans (
  loan_key TEXT PRIMARY KEY, display_name TEXT NOT NULL, lender TEXT,
  linked_account_key TEXT NOT NULL REFERENCES accounts(account_key) ON UPDATE CASCADE ON DELETE RESTRICT,
  principal_original REAL NOT NULL, principal_current REAL NOT NULL, annual_interest_rate REAL NOT NULL,
  repayment_type TEXT NOT NULL DEFAULT 'interest_only_flexible', currency TEXT NOT NULL DEFAULT 'TWD',
  status TEXT NOT NULL DEFAULT 'active', note TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
""",
    "loan_payments": """
CREATE TABLE loan_payments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  loan_key TEXT NOT NULL REFERENCES loans(loan_key) ON UPDATE CASCADE ON DELETE RESTRICT,
  transaction_id INTEGER REFERENCES transactions(id) ON UPDATE CASCADE ON DELETE SET NULL,
  payment_date TEXT NOT NULL,
  payment_account_key TEXT NOT NULL REFERENCES accounts(account_key) ON UPDATE CASCADE ON DELETE RESTRICT,
  total_payment REAL NOT NULL, interest_component REAL NOT NULL DEFAULT 0,
  principal_component REAL NOT NULL DEFAULT 0, principal_remaining_after REAL NOT NULL,
  note TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
""",
    "meta": """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
""",
}

# Indexes present in the production v1 database (TECH-SPEC 附錄 A names them in
# a comment; definitions copied from the live sqlite_master).
V1_INDEX_DDL: list[str] = [
    "CREATE INDEX idx_transactions_account ON transactions(account_key)",
    "CREATE INDEX idx_transactions_category ON transactions(category_key)",
    "CREATE INDEX idx_transactions_date ON transactions(date)",
    "CREATE INDEX idx_transactions_timestamp ON transactions(timestamp)",
    "CREATE INDEX idx_transactions_type ON transactions(transaction_type)",
    "CREATE INDEX idx_raw_events_event_type ON raw_events(event_type)",
    "CREATE INDEX idx_raw_events_idempotency_key ON raw_events(idempotency_key)",
    "CREATE INDEX idx_raw_events_received_at ON raw_events(received_at)",
    "CREATE INDEX idx_balance_snapshots_account ON balance_snapshots(account_key)",
    "CREATE INDEX idx_balance_snapshots_date ON balance_snapshots(snapshot_date)",
    "CREATE INDEX idx_loan_payments_date ON loan_payments(payment_date)",
    "CREATE INDEX idx_loan_payments_loan ON loan_payments(loan_key)",
]

# Order matters: referenced tables first.
V1_CREATE_ORDER: list[str] = [
    "accounts",
    "account_aliases",
    "categories",
    "raw_events",
    "transactions",
    "balance_snapshots",
    "loans",
    "loan_payments",
    "meta",
]

# Tables whose existing rows must be byte-identical after the structural
# migration (meta is handled separately because schema_version intentionally
# changes from 1 to 2).
V1_DATA_TABLES: tuple[str, ...] = (
    "accounts",
    "account_aliases",
    "categories",
    "transactions",
    "raw_events",
    "balance_snapshots",
    "loans",
    "loan_payments",
)


def create_v1_schema(connection) -> None:
    """Create the full v1 schema on an empty database."""

    for table in V1_CREATE_ORDER:
        connection.execute(V1_TABLE_DDL[table])
    for statement in V1_INDEX_DDL:
        connection.execute(statement)
