// 财务接口。Money 是十进制字符串。运行期仍须校验 HTTP 响应。
export type Id = string;
export type Pk = string;
export type Money = string;
export type Currency = string;
export type Time = string;
export type Day = string;
export type Count = number;
export type Text = string;
export type Bool = boolean;
export type Coverage = 'NO_SHOPS' | 'NO_ROWS' | 'PARTIAL' | 'OBSERVED';
export type Basis = 'MIXED' | 'PAID_AT' | 'STATEMENT_TIME' | 'ORDER_TIME' | 'ALL_TIME';
export type Payment = 'PAID' | 'PROCESSING' | 'FAILED' | 'OTHER' | 'UNKNOWN';
export type Link = 'LINKED' | 'WAITING' | 'NO_REFERENCE';
export type PC = 'MATCH' | 'AMOUNT_MISMATCH' | 'MISSING_AMOUNT' | 'CURRENCY_MISMATCH' | 'NO_BILLS';
export type BC =
  | 'MATCH'
  | 'AMOUNT_MISMATCH'
  | 'MISSING_AMOUNT'
  | 'UNVERIFIED'
  | 'NO_DETAILS'
  | 'COUNT_MISMATCH';
export type OS = 'PAID' | 'PROCESSING' | 'MIXED' | 'OTHER' | 'INCOMPLETE';
export type Role = 'NET' | 'BRIDGE' | 'DETAIL';
export type Entity = 'PAYOUT' | 'STATEMENT' | 'ORDER' | 'TRANSACTION';
export interface Shop {
  shopPk: Pk;
  label: Text;
}
export type FinanceScope =
  | { kind: 'payout'; shop: Shop; payoutId: Id; currency: Currency }
  | { kind: 'statement'; shop: Shop; payoutId?: Id; statementId: Id; currency: Currency };
export interface Meta {
  displayCurrency: 'CNY';
  fxUpdatedAt: string | null;
  fxStale: boolean;
  missingRates: string[];
  asOf: Time;
  basis: Basis;
  start: Day | null;
  end: Day | null;
  currency: Currency | null;
  coverage: Coverage;
  observedShops: Count;
  selectedShops: Count;
  verifiedBills: Count | null;
  bills: Count | null;
  lastPublishedAt: Time | null;
}
export interface Bootstrap {
  fxSnapshotId: string | null;
  asOf: Time;
  shops: Shop[];
  currencies: Currency[];
  today: Day;
  latestBillDay: Day | null;
  coverage: Coverage;
}
export interface Metrics {
  paidAmount: Money | null;
  paidCount: Count;
  billedAmount: Money | null;
  billCount: Count;
  processingAmount: Money | null;
  processingCount: Count;
  signedDelta: Money | null;
  absoluteDelta: Money | null;
  mismatchCount: Count;
  incomparableCount: Count;
  unverifiedCount: Count;
  paidNoReferenceCount: Count;
  pendingLinkCount: Count;
  billIssueCount: Count;
}
export interface Trend {
  day: Day;
  totals: Metrics;
}
export interface StoreTotals {
  shop: Shop;
  totals: Metrics;
}
export interface Overview {
  meta: Meta;
  totals: Metrics | null;
  days: Trend[];
  byShop: StoreTotals[];
}
export interface Payout {
  shop: Shop;
  payoutId: Id;
  paidAt: Time | null;
  status: Payment;
  rawStatus: Text | null;
  amount: Money | null;
  currency: Currency | null;
  settlementAmount: Money | null;
  settlementCurrency: Currency | null;
  billCount: Count;
  openBills: Count;
  billNet: Money | null;
  delta: Money | null;
  check: PC;
  revision: Count;
}
export interface Statement {
  shop: Shop;
  statementId: Id;
  aliasId: Id | null;
  statementTime: Time;
  currency: Currency;
  net: Money | null;
  status: Payment;
  rawStatus: Text | null;
  link: Link;
  payoutId: Id | null;
  check: BC;
  verified: Bool;
  delta: Money | null;
  formulaDelta: Money | null;
  formulaIssues: Count | null;
  revision: Count;
}
export interface Order {
  shop: Shop;
  orderId: Id;
  orderPk: Pk | null;
  orderTime: Time | null;
  currency: Currency;
  status: OS;
  paidNet: Money | null;
  processingNet: Money | null;
  allObservedPaidNet: Money | null;
  paidCount: Count;
  processingCount: Count;
  otherCount: Count;
  missingCount: Count;
  txCount: Count;
}
export interface Transaction {
  shop: Shop;
  statementId: Id;
  transactionId: Id;
  statementTime: Time;
  transactionTime: Time | null;
  orderCreatedAt: Time | null;
  currency: Currency;
  type: Text;
  orderId: Id | null;
  adjustmentOrderId: Id | null;
  adjustmentId: Id | null;
  status: Payment;
  net: Money | null;
  revenue: Money | null;
  fee: Money | null;
  adjustment: Money | null;
  formulaDelta: Money | null;
  selectedAmount: Money | null;
}
export interface Component {
  code: Id;
  label: Text;
  category: Text;
  role: Role;
  currency: Currency;
  paid: Money | null;
  processing: Money | null;
  other: Money | null;
  presentCount: Count;
  nonzeroCount: Count;
}
export interface Part {
  code: Id;
  label: Text;
  category: Text;
  role: Role;
  amount: Money | null;
}
export interface Hit {
  entity: Entity;
  shop: Shop;
  externalId: Id;
  statementId: Id | null;
  currency: Currency | null;
  occurredAt: Time | null;
}
export interface PaymentInfo {
  beforeExchangeAmount: Money | null;
  beforeExchangeCurrency: Currency | null;
  reserveAmount: Money | null;
  reserveCurrency: Currency | null;
  exchangeRate: Text | null;
}
export interface PayoutDetail {
  meta: Meta;
  item: Payout;
  info: PaymentInfo;
  items: Statement[];
  total: Count;
  nextCursor: Text | null;
}
export interface StatementDetail {
  meta: Meta;
  item: Statement;
  revenue: Money | null;
  fee: Money | null;
  adjustment: Money | null;
  paymentTime: Time | null;
  detailNet: Money | null;
  detailCount: Count | null;
  items: Transaction[];
  total: Count | null;
  nextCursor: Text | null;
}
export interface TransactionDetail {
  meta: Meta;
  item: Transaction;
  parts: Part[];
  linkedOrderId: Id | null;
}
export interface OrderDetail {
  meta: Meta;
  item: Order;
  items: Transaction[];
  total: Count;
  nextCursor: Text | null;
}
export interface ComponentList {
  meta: Meta;
  totals: Component[];
  items: Component[];
  total: Count;
  nextCursor: Text | null;
}
export interface PayoutList {
  meta: Meta;
  items: Payout[];
  total: Count;
  nextCursor: Text | null;
}
export interface StatementList {
  meta: Meta;
  items: Statement[];
  total: Count;
  nextCursor: Text | null;
}
export interface TransactionList {
  meta: Meta;
  items: Transaction[];
  total: Count;
  nextCursor: Text | null;
}
export interface OrderList {
  meta: Meta;
  items: Order[];
  total: Count;
  nextCursor: Text | null;
}
export interface HitList {
  meta: Meta;
  items: Hit[];
  total: Count;
  nextCursor: Text | null;
}
