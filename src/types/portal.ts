import type { Transaction } from './ledger';

export type PortalCapabilities = {
  schema_version: number;
  features: Record<string, boolean> & { cash_expense_history: boolean };
  history: { endpoint: string; max_days: number; max_limit: number; default_limit: number; scope: string };
  write_scope: { types: string[]; account_groups: string[]; currencies: string[]; account_currency?: boolean };
};
export type PortfolioValue = {
  state: 'live'|'delayed'|'recent'|'close'|'stale'|'partial'|'unpriced'|'empty'|'unavailable';
  amount: string|null;
  currency: 'TWD';
  as_of: string|null;
  unrealized_pct?: string|null;
  day_pct?: string|null;
};
export type HistoryQuery = { from: string; to: string; limit?: number; account?: string; cursor?: string; mode?: string; category?: string; tag?: string; type?: string; q?: string; min?: string; max?: string; sort?: string; currency?: string; merchant?: string; project?: string; exclude_projects?:'true' };
export type HistoryPage = {
  rows: Transaction[];
  summary?: SearchSummary;
  facets?: SearchFacets;
  next_cursor: string | null;
  coverage: {
    snapshot?: string; scope: string; from: string; to: string; account_key: string | null;
    as_of: string; id_ceiling?: number; has_more: boolean; excluded_invalid: number; complete: boolean;
  };
};

export type SearchSummary={count:number;income:string;expense:string;net:string;currency:string;decimals:number};
export type SearchFacets={accounts:{key:string;name:string}[];categories:{key:string;name:string;parent:string|null}[];tags:{tag_id:string;name:string}[];currencies:string[];projects?:{key:string;name:string}[]};
export type CsvExport={csv:string;filename:string;summary:SearchSummary;coverage:{snapshot:string;complete:boolean}};
