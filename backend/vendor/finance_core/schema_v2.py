"""v2 schema DDL, verbatim from TECH-SPEC §3.2.

Statements are split into the order required by TECH-SPEC §4 step 4:

1. ``STEP_CREATE_CORE``   – currencies, projects, recurring_rules (referenced
   by the ``ALTER TABLE transactions`` statements).
2. ``STEP_TRANSACTIONS``  – new ``transactions`` columns and indexes.
3. ``STEP_NEW_TABLES``    – every other new table/index/view.
4. ``STEP_ALTER_ACCOUNTS_CATEGORIES`` – ``accounts`` and ``categories`` columns.

``STEP_ALL`` is what a migration executes, in that order.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# 4.1 currencies / projects / recurring_rules must exist before transactions
#     can reference them (§3.2 note).
# ---------------------------------------------------------------------------

CURRENCIES = """
CREATE TABLE IF NOT EXISTS currencies (
  code TEXT PRIMARY KEY,                -- 'TWD','USDT','JPY','USD'
  display_name TEXT NOT NULL,
  minor_exponent INTEGER NOT NULL CHECK (minor_exponent BETWEEN 0 AND 8),
  symbol TEXT
)
"""

CURRENCIES_SEED = """
INSERT OR IGNORE INTO currencies VALUES
 ('TWD','新台幣',2,'NT$'),('USDT','Tether',6,'USDT'),
 ('JPY','日圓',0,'¥'),('USD','美元',2,'US$')
"""

PROJECTS = """
CREATE TABLE IF NOT EXISTS projects (
  project_id TEXT PRIMARY KEY,           -- UUID
  name TEXT NOT NULL,
  start_date TEXT NOT NULL, end_date TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('planned','active','closed','archived')),
  count_in_monthly_budget INTEGER NOT NULL DEFAULT 1 CHECK (count_in_monthly_budget IN (0,1)),
  note TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  CHECK (end_date >= start_date))
"""

RECURRING_RULES = """
CREATE TABLE IF NOT EXISTS recurring_rules (
  rule_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  template_json TEXT NOT NULL,            -- 與 §5.2 create 請求同結構（不含 idempotency_key、timestamp）
  freq TEXT NOT NULL CHECK (freq IN ('daily','weekly','monthly','yearly')),
  interval INTEGER NOT NULL DEFAULT 1 CHECK (interval >= 1),
  by_weekday INTEGER CHECK (by_weekday BETWEEN 1 AND 7),     -- ISO：1=週一
  by_monthday INTEGER CHECK (by_monthday BETWEEN 1 AND 31),  -- 31 表示月底（不足的月份取最後一天）
  time_local TEXT NOT NULL DEFAULT '08:00:00',
  start_date TEXT NOT NULL, end_date TEXT,
  mode TEXT NOT NULL DEFAULT 'confirm' CHECK (mode IN ('confirm','auto')),  -- [DECISION] 預設 confirm
  is_active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL)
"""

STEP_CREATE_CORE: list[str] = [
    CURRENCIES,
    CURRENCIES_SEED,
    PROJECTS,
    RECURRING_RULES,
]

# ---------------------------------------------------------------------------
# 4.2 transactions: new columns + indexes (§3.2.2)
# ---------------------------------------------------------------------------

STEP_TRANSACTIONS: list[str] = [
    "ALTER TABLE transactions ADD COLUMN amount_minor INTEGER",
    "ALTER TABLE transactions ADD COLUMN signed_amount_minor INTEGER",
    "ALTER TABLE transactions ADD COLUMN transfer_group_id TEXT",
    "ALTER TABLE transactions ADD COLUMN transfer_leg TEXT CHECK (transfer_leg IN ('out','in'))",
    "ALTER TABLE transactions ADD COLUMN project_id TEXT REFERENCES projects(project_id) ON UPDATE CASCADE ON DELETE SET NULL",
    "ALTER TABLE transactions ADD COLUMN recurring_rule_id TEXT REFERENCES recurring_rules(rule_id) ON UPDATE CASCADE ON DELETE SET NULL",
    "ALTER TABLE transactions ADD COLUMN version INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE transactions ADD COLUMN fee_of_transaction_id INTEGER",
    "CREATE INDEX IF NOT EXISTS idx_tx_transfer_group ON transactions(transfer_group_id)",
    "CREATE INDEX IF NOT EXISTS idx_tx_project ON transactions(project_id)",
    "CREATE INDEX IF NOT EXISTS idx_tx_account_date ON transactions(account_key, date, time, id)",
    "CREATE INDEX IF NOT EXISTS idx_tx_merchant ON transactions(merchant)",
]

# ---------------------------------------------------------------------------
# 4.3 every other new table / index / view (§3.2.3 – §3.2.13)
# ---------------------------------------------------------------------------

TRANSACTIONS_TRASH = """
CREATE TABLE IF NOT EXISTS transactions_trash (
  id INTEGER PRIMARY KEY,               -- 保留原 id，還原時放回同 id
  row_json TEXT NOT NULL,               -- 原列完整 JSON（權威）
  idempotency_key TEXT NOT NULL,
  transfer_group_id TEXT,
  date TEXT NOT NULL,
  account_key TEXT NOT NULL,
  deleted_at TEXT NOT NULL,
  deleted_by TEXT NOT NULL,             -- 'web:<email>' / 'telegram-hermes' ...
  delete_reason TEXT,
  purge_after TEXT NOT NULL             -- deleted_at + 30 天
)
"""

TRANSACTION_HISTORY = """
CREATE TABLE IF NOT EXISTS transaction_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  transaction_id INTEGER NOT NULL,      -- 不設 FK（刪除後仍需保留）
  action TEXT NOT NULL CHECK (action IN ('create','update','delete','restore','purge','migrate')),
  actor TEXT NOT NULL,                  -- 'web:<email>' / source 名稱
  request_id TEXT,
  before_json TEXT,
  after_json TEXT,
  changed_fields TEXT,                  -- JSON array
  created_at TEXT NOT NULL
)
"""

CATEGORY_ALIASES_V2 = """
CREATE TABLE IF NOT EXISTS category_aliases (           -- 取代三份寫死的 alias
  alias TEXT PRIMARY KEY,
  category_key TEXT NOT NULL REFERENCES categories(category_key) ON UPDATE CASCADE ON DELETE CASCADE,
  created_at TEXT NOT NULL
)
"""

TAGS = """
CREATE TABLE IF NOT EXISTS tags (
  tag_id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, sort_order INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL)
"""

TRANSACTION_TAGS = """
CREATE TABLE IF NOT EXISTS transaction_tags (
  transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
  tag_id TEXT NOT NULL REFERENCES tags(tag_id) ON DELETE CASCADE,
  PRIMARY KEY (transaction_id, tag_id))
"""

PROJECT_BUDGETS = """
CREATE TABLE IF NOT EXISTS project_budgets (
  project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
  currency TEXT NOT NULL REFERENCES currencies(code),
  category_key TEXT REFERENCES categories(category_key) ON DELETE CASCADE,  -- NULL = 專案總預算
  amount_minor INTEGER NOT NULL CHECK (amount_minor >= 0),
  PRIMARY KEY (project_id, currency, category_key))
"""

BUDGETS = """
CREATE TABLE IF NOT EXISTS budgets (
  budget_id TEXT PRIMARY KEY,
  category_key TEXT REFERENCES categories(category_key) ON DELETE CASCADE,  -- NULL = 月總預算
  currency TEXT NOT NULL DEFAULT 'TWD' REFERENCES currencies(code),
  amount_minor INTEGER NOT NULL CHECK (amount_minor >= 0),
  effective_from TEXT NOT NULL,          -- 'YYYY-MM'，從此月起適用，直到下一筆同分類 effective_from
  rollover INTEGER NOT NULL DEFAULT 0 CHECK (rollover IN (0,1)),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE (category_key, currency, effective_from))
"""

SAVINGS_GOALS = """
CREATE TABLE IF NOT EXISTS savings_goals (
  goal_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  currency TEXT NOT NULL DEFAULT 'TWD' REFERENCES currencies(code),
  target_minor INTEGER NOT NULL CHECK (target_minor > 0),
  start_minor INTEGER NOT NULL DEFAULT 0,
  start_date TEXT NOT NULL,
  deadline TEXT,                          -- 'YYYY-MM-DD'
  progress_mode TEXT NOT NULL CHECK (progress_mode IN ('linked_account','manual')),
  linked_account_key TEXT REFERENCES accounts(account_key),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','achieved','archived')),
  note TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  CHECK (progress_mode = 'manual' OR linked_account_key IS NOT NULL))
"""

SAVINGS_GOAL_ENTRIES = """
CREATE TABLE IF NOT EXISTS savings_goal_entries (     -- manual 模式的存入/取出（不影響帳戶餘額）
  entry_id TEXT PRIMARY KEY,
  goal_id TEXT NOT NULL REFERENCES savings_goals(goal_id) ON DELETE CASCADE,
  entry_date TEXT NOT NULL,
  amount_minor INTEGER NOT NULL,          -- 正=存入，負=取出
  note TEXT,
  linked_transaction_id INTEGER,          -- 若同時記了一筆轉帳，可連結
  created_at TEXT NOT NULL)
"""

RECURRING_OCCURRENCES = """
CREATE TABLE IF NOT EXISTS recurring_occurrences (
  rule_id TEXT NOT NULL REFERENCES recurring_rules(rule_id) ON DELETE CASCADE,
  due_date TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending','confirmed','skipped')),
  transaction_id INTEGER,
  decided_at TEXT,
  PRIMARY KEY (rule_id, due_date))
"""

RECONCILIATIONS = """
CREATE TABLE IF NOT EXISTS reconciliations (
  reconciliation_id TEXT PRIMARY KEY,
  account_key TEXT NOT NULL REFERENCES accounts(account_key),
  as_of TEXT NOT NULL,                    -- ISO timestamp（實際餘額的時間點）
  currency TEXT NOT NULL REFERENCES currencies(code),
  actual_minor INTEGER NOT NULL,          -- 使用者輸入的實際餘額（負債為負）
  computed_minor INTEGER NOT NULL,        -- 當下計算餘額
  diff_minor INTEGER NOT NULL,            -- actual − computed
  resolution TEXT NOT NULL CHECK (resolution IN ('matched','adjusted','left_open')),
  adjustment_transaction_id INTEGER,
  balance_snapshot_id INTEGER REFERENCES balance_snapshots(id),  -- 同步寫一筆 snapshot，相容舊讀取者
  actor TEXT NOT NULL, note TEXT, created_at TEXT NOT NULL)
"""

MERCHANT_STATS = """
CREATE VIEW IF NOT EXISTS merchant_stats AS
SELECT merchant,
       COUNT(*) AS use_count,
       MAX(timestamp) AS last_used_at
FROM transactions
WHERE merchant IS NOT NULL AND merchant <> ''
GROUP BY merchant
"""

STEP_NEW_TABLES: list[str] = [
    TRANSACTIONS_TRASH,
    "CREATE INDEX IF NOT EXISTS idx_trash_purge ON transactions_trash(purge_after)",
    TRANSACTION_HISTORY,
    "CREATE INDEX IF NOT EXISTS idx_history_tx ON transaction_history(transaction_id, id)",
    CATEGORY_ALIASES_V2,
    TAGS,
    TRANSACTION_TAGS,
    PROJECT_BUDGETS,
    BUDGETS,
    SAVINGS_GOALS,
    SAVINGS_GOAL_ENTRIES,
    RECURRING_OCCURRENCES,
    RECONCILIATIONS,
    "CREATE INDEX IF NOT EXISTS idx_recon_account ON reconciliations(account_key, as_of)",
    MERCHANT_STATS,
]

# ---------------------------------------------------------------------------
# 4.4 accounts / categories new columns (§3.2.5, §3.2.6)
# ---------------------------------------------------------------------------

STEP_ALTER_ACCOUNTS_CATEGORIES: list[str] = [
    """ALTER TABLE accounts ADD COLUMN account_group TEXT
  CHECK (account_group IN ('cash','bank','credit_card','stored_value','investment','liability','receivable','other'))""",
    "ALTER TABLE accounts ADD COLUMN opening_balance_minor INTEGER",
    "ALTER TABLE accounts ADD COLUMN opening_date TEXT",
    "ALTER TABLE accounts ADD COLUMN statement_day INTEGER CHECK (statement_day BETWEEN 1 AND 31)",
    "ALTER TABLE accounts ADD COLUMN due_day INTEGER CHECK (due_day BETWEEN 1 AND 31)",
    "ALTER TABLE accounts ADD COLUMN credit_limit_minor INTEGER",
    "ALTER TABLE accounts ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE accounts ADD COLUMN icon TEXT",
    "ALTER TABLE accounts ADD COLUMN reconcile_reminder_days INTEGER NOT NULL DEFAULT 30",
    """ALTER TABLE categories ADD COLUMN kind TEXT NOT NULL DEFAULT 'expense'
  CHECK (kind IN ('expense','income','system'))""",
    "ALTER TABLE categories ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE categories ADD COLUMN icon TEXT",
    "ALTER TABLE categories ADD COLUMN is_hidden INTEGER NOT NULL DEFAULT 0 CHECK (is_hidden IN (0,1))",
    "ALTER TABLE categories ADD COLUMN is_fixed_expense INTEGER NOT NULL DEFAULT 0 CHECK (is_fixed_expense IN (0,1))",
    "ALTER TABLE categories ADD COLUMN moze_source_names TEXT",
]

STEP_ALL: list[str] = (
    STEP_CREATE_CORE + STEP_TRANSACTIONS + STEP_NEW_TABLES + STEP_ALTER_ACCOUNTS_CATEGORIES
)

NEW_TABLES: tuple[str, ...] = (
    "currencies",
    "projects",
    "recurring_rules",
    "transactions_trash",
    "transaction_history",
    "category_aliases",
    "tags",
    "transaction_tags",
    "project_budgets",
    "budgets",
    "savings_goals",
    "savings_goal_entries",
    "recurring_occurrences",
    "reconciliations",
)

NEW_VIEWS: tuple[str, ...] = ("merchant_stats",)

NEW_COLUMNS: dict[str, tuple[str, ...]] = {
    "transactions": (
        "amount_minor",
        "signed_amount_minor",
        "transfer_group_id",
        "transfer_leg",
        "project_id",
        "recurring_rule_id",
        "version",
        "fee_of_transaction_id",
    ),
    "accounts": (
        "account_group",
        "opening_balance_minor",
        "opening_date",
        "statement_day",
        "due_day",
        "credit_limit_minor",
        "sort_order",
        "icon",
        "reconcile_reminder_days",
    ),
    "categories": (
        "kind",
        "sort_order",
        "icon",
        "is_hidden",
        "is_fixed_expense",
        "moze_source_names",
    ),
}

NEW_INDEXES: tuple[str, ...] = (
    "idx_tx_transfer_group",
    "idx_tx_project",
    "idx_tx_account_date",
    "idx_tx_merchant",
    "idx_trash_purge",
    "idx_history_tx",
    "idx_recon_account",
)

# ---------------------------------------------------------------------------
# Structural backfill inputs (§4 step 5, 附錄 B)
# ---------------------------------------------------------------------------

# 附錄 B: current accounts and their v2 account_group.  The three accounts
# marked *(新)* do not exist in v1 but are included so a future account with
# that key is grouped correctly instead of falling back.
ACCOUNT_GROUP_MAP: dict[str, str] = {
    "Wallet_TWD": "cash",
    "ESunBank": "bank",
    "LINEBank": "bank",
    "CathayLivingBank": "bank",
    "Settle_up": "receivable",
    "Account9": "other",
    "Account10": "other",
    "CubeCreditCard": "credit_card",
    "CathayBank": "investment",
    "Brokerage": "investment",
    "CryptoWallet_USDT": "investment",
    "ExampleInsuranceAccount": "investment",
    "ExampleLiabilityAccount": "liability",
    "ESunUnicard": "credit_card",
    "PostOffice": "bank",
    "EasyCard": "stored_value",
}

# Used only for accounts missing from 附錄 B (e.g. created after the spec).
# Only unambiguous account types are derived; anything else becomes 'other'
# (the explicit "用途待確認" bucket) and is counted in the report as `fallback`
# so an unmapped account can never be silently mis-grouped.
ACCOUNT_GROUP_FALLBACK_BY_TYPE: dict[str, str] = {
    "credit_card": "credit_card",
    "investment": "investment",
    "receivable": "receivable",
    "payable": "liability",
    "cash": "other",
    "debt": "other",
    "other": "other",
}

# §4 step 5: income -> income; investment、loan_principal -> system; 其餘 -> expense.
CATEGORY_KIND_INCOME = "income"
CATEGORY_KIND_SYSTEM = ("investment", "loan_principal")
CATEGORY_KIND_DEFAULT = "expense"
