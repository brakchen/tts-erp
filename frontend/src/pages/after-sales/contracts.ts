// Proposed wire contract. API prefix /v2/after-sales. Ratios are 0..1; pp are percentage points.
export type Day = string; // ISO YYYY-MM-DD in Asia/Ho_Chi_Minh
export type Scope = "shop" | "spu";
export type Metric = "size" | "description" | "either";
export type Decision =
  | "NO_DELIVERIES"
  | "LOW_SAMPLE"
  | "LOW_BASE"
  | "ZERO_BASE"
  | "REVIEW"
  | "CHECK_PARTS"
  | "NORMAL";
export interface CohortQuery {
  signedTo?: Day;
  days: 7 | 14 | 28;
  scope: Scope;
  shopPk?: number;
  spuPk?: number;
  spuIdSearch?: string;
  metric: Metric;
  onlyProblems: boolean;
  limit: number;
  offset: number;
}
export interface Counts {
  orders: number;
  units: number | null;
  wrong: number;
  fit: number;
  size: number;
  description: number;
  either: number;
}
export interface Shares {
  problem: number | null;
  units: number | null;
  orders: number | null;
  problemMinusUnitsPp: number | null;
  problemMinusOrdersPp: number | null;
}
export interface Comparison {
  rate: number | null;
  baselineRate: number | null;
  deltaPp: number | null;
  multiple: number | null;
  signal: Decision;
  shares: Shares | null;
}
export interface CohortRow {
  baselineShares?: Shares;
  scope: Scope | "all";
  shopPk: number | null;
  spuPk: number | null;
  spuId: string | null;
  current: Counts;
  baseline: Counts;
  metrics: Record<Metric, Comparison>;
}
export interface CohortWindow {
  signedFrom: Day;
  signedTo: Day;
  baselineFrom: Day;
  baselineTo: Day;
  observedThrough: Day;
  observationHours: 336;
  timezone: "Asia/Ho_Chi_Minh";
}
type Source = "orders" | "after_sales" | "logistics";
export interface Coverage {
  mode: "FULL" | "PARTIAL" | "HISTORICAL" | "UNAVAILABLE";
  includedCount: number;
  authorizedCount: number;
  includedShopPks: number[];
  shops: {
    shopPk: number;
    state: "READY" | "STALE" | "MISSING";
    missingSources: Source[];
    staleSources: Source[];
    failedSources: Source[];
    sourceTimes: Record<Source, string | null>;
    completeThrough: Day | null;
    logistics: {
      updating: boolean;
      lastOutcome: string | null;
      failedOrders: number | null;
      unprocessedOrders: number | null;
    };
  }[];
}
export interface Watermark {
  coverage?: Coverage;
  generatedAt: string;
  completeThrough: Day | null;
  stale: boolean;
  revision: string;
}
export interface CohortPage {
  window: CohortWindow;
  watermark: Watermark;
  summary: CohortRow;
  shops: CohortRow[];
  items: CohortRow[];
  total: number;
  limit: number;
  offset: number;
  warnings: { code: string; count: number | null }[];
}
export interface CohortEvidenceQuery {
  shopPk: number;
  spuPk?: number;
  metric: Metric;
  period: "current" | "baseline";
  signedTo: Day;
  days: 7 | 14 | 28;
  revision: string;
  limit: number;
  offset: number;
}
export interface CohortEvidence {
  orderPk: number;
  orderId: string;
  signedAt: string;
  observedUntil: string;
  cases: {
    casePk: number;
    reason: Reason;
    handledAt?: string;
    reasonCode?: string;
    createdAt: string;
  }[];
}
export interface EvidencePage {
  archiveTotal?: number;
  archive?: {
    cycle: number;
    casePk: number;
    orderId: string;
    reasonCode?: string;
    rules: string[];
  }[];
  changes?: { actor: string; payload: FollowChange; created_at: string }[];
  contributors?: { spuId: string; orders: number }[];
  items: CohortEvidence[];
  total: number;
  limit: number;
  offset: number;
  watermark: Watermark;
}
export type Reason =
  | "size"
  | "wrong"
  | "fit"
  | "description"
  | "wrong_product"
  | "variation"
  | "pickup_timeout";
export type Rule =
  "FREQUENT" | "BURST" | "RECURRING" | "CONCENTRATED" | "RATE" | "REOPENED";
export type Follow = "OPEN" | "IN_PROGRESS" | "OBSERVING" | "CLOSED";
export interface MonitorQuery {
  from: Day;
  to: Day;
  shopPk?: number;
  spuPk?: number;
  reason?: Reason;
  scope: Scope;
  view: "recent" | "history" | "all" | "followed";
  limit: number;
  offset: number;
}
export interface MonitorGroup {
  closeSuggested?: boolean;
  owner?: string;
  reviewOn?: string;
  version?: number;
  groupKey: string;
  shopPk: number;
  spuPk: number | null;
  spuId: string | null;
  reason: Reason;
  cases: number;
  orders: number;
  orders7: number;
  orders30: number;
  days: number;
  days30: number;
  peak2in7: number;
  shopOrders7: number;
  shopOrders30: number;
  latestAt: string;
  rules: Rule[];
  state: Follow | null;
  eventId: string | null;
  daily: { day: Day; orders: number }[];
}
export interface Overview {
  watermark: Watermark;
  summary: {
    cases: number;
    withdrawn: number;
    validOrders: number;
    completedOrders?: number;
    monitoredOrders: number;
  };
  matrix: {
    shopPk: number;
    uniqueOrders: number;
    byReason: Record<Reason, number>;
  }[];
}
export interface GroupPage {
  settings?: {
    version: number | null;
    sender: string;
    freqSpu: number;
    freqShop: number;
  };
  reviewTotal?: number;
  reviews?: {
    groupKey: string;
    shopPk: number;
    spuPk: number | null;
    spuId: string | null;
    reason: "size" | "description";
    signedTo: string;
    comparison: Comparison;
    state?: Follow;
    version?: number;
    eventId?: string;
  }[];
  watermark: Watermark;
  items: MonitorGroup[];
  total: number;
  limit: number;
  offset: number;
}
export interface FollowChange {
  expectedVersion: number;
  state: Follow;
  owner?: string;
  subtype?: string;
  note?: string;
  reviewOn?: Day;
}
