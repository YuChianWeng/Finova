import type { Transaction } from './ledger';

export type PortalCapabilities = {
  schema_version: number;
  features: Record<string, boolean> & { cash_expense_history: boolean };
  history: { endpoint: string; max_days: number; max_limit: number; default_limit: number; scope: string };
  write_scope: { types: string[]; account_groups: string[]; currencies: string[] };
};
export type HistoryQuery = { from: string; to: string; limit?: number; account?: string; cursor?: string };
export type HistoryPage = {
  rows: Transaction[];
  next_cursor: string | null;
  coverage: {
    scope: string; from: string; to: string; account_key: string | null;
    as_of: string; id_ceiling: number; has_more: boolean; excluded_invalid: number; complete: boolean;
  };
};
