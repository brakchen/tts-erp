from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Shop(BaseModel):
    shopPk: str
    label: str


class Meta(BaseModel):
    displayCurrency: Literal["CNY"] | None = None
    fxUpdatedAt: str | None = None
    fxStale: bool = False
    missingRates: list[str] = Field(default_factory=list)
    asOf: str
    basis: Literal["MIXED", "PAID_AT", "STATEMENT_TIME", "ORDER_TIME", "ALL_TIME"]
    start: str | None
    end: str | None
    currency: str | None
    coverage: Literal["NO_SHOPS", "NO_ROWS", "PARTIAL", "OBSERVED"]
    observedShops: int
    selectedShops: int
    verifiedBills: int | None
    bills: int | None
    lastPublishedAt: str | None


class Metrics(BaseModel):
    paidAmount: str | None
    paidCount: int
    billedAmount: str | None
    billCount: int
    processingAmount: str | None
    processingCount: int
    signedDelta: str | None
    absoluteDelta: str | None
    mismatchCount: int
    incomparableCount: int
    unverifiedCount: int
    paidNoReferenceCount: int
    pendingLinkCount: int
    billIssueCount: int


class Trend(BaseModel):
    day: str
    totals: Metrics


class StoreTotals(BaseModel):
    shop: Shop
    totals: Metrics


class Overview(BaseModel):
    meta: Meta
    totals: Metrics | None
    days: list[Trend]
    byShop: list[StoreTotals]


class Payout(BaseModel):
    shop: Shop
    payoutId: str
    paidAt: str | None
    status: Literal["PAID", "PROCESSING", "FAILED", "OTHER", "UNKNOWN"]
    rawStatus: str | None
    amount: str | None
    currency: str | None
    settlementAmount: str | None
    settlementCurrency: str | None
    billCount: int
    openBills: int
    billNet: str | None
    delta: str | None
    check: Literal[
        "MATCH", "AMOUNT_MISMATCH", "MISSING_AMOUNT", "CURRENCY_MISMATCH", "NO_BILLS"
    ]
    revision: int


class Statement(BaseModel):
    shop: Shop
    statementId: str
    aliasId: str | None = None
    statementTime: str
    currency: str
    net: str | None
    status: Literal["PAID", "PROCESSING", "FAILED", "OTHER", "UNKNOWN"]
    rawStatus: str | None
    link: Literal["LINKED", "WAITING", "NO_REFERENCE"]
    payoutId: str | None
    check: Literal[
        "MATCH",
        "AMOUNT_MISMATCH",
        "MISSING_AMOUNT",
        "UNVERIFIED",
        "NO_DETAILS",
        "COUNT_MISMATCH",
    ]
    verified: bool
    delta: str | None
    formulaDelta: str | None
    formulaIssues: int | None
    revision: int


class Order(BaseModel):
    shop: Shop
    orderId: str
    orderPk: str | None
    orderTime: str | None
    currency: str
    status: Literal["PAID", "PROCESSING", "MIXED", "OTHER", "INCOMPLETE"]
    paidNet: str | None
    processingNet: str | None
    allObservedPaidNet: str | None
    paidCount: int
    processingCount: int
    otherCount: int
    missingCount: int
    txCount: int


class Transaction(BaseModel):
    shop: Shop
    statementId: str
    transactionId: str
    statementTime: str
    transactionTime: str | None
    orderCreatedAt: str | None
    currency: str
    type: str
    orderId: str | None
    adjustmentOrderId: str | None
    adjustmentId: str | None
    status: Literal["PAID", "PROCESSING", "FAILED", "OTHER", "UNKNOWN"]
    net: str | None
    revenue: str | None
    fee: str | None
    adjustment: str | None
    formulaDelta: str | None
    selectedAmount: str | None


class Component(BaseModel):
    code: str
    label: str
    category: str
    role: Literal["NET", "BRIDGE", "DETAIL"]
    currency: str
    paid: str | None
    processing: str | None
    other: str | None
    presentCount: int
    nonzeroCount: int


class Part(BaseModel):
    code: str
    label: str
    category: str
    role: Literal["NET", "BRIDGE", "DETAIL"]
    amount: str | None


class Hit(BaseModel):
    entity: Literal["PAYOUT", "STATEMENT", "ORDER", "TRANSACTION"]
    shop: Shop
    externalId: str
    statementId: str | None
    currency: str | None
    occurredAt: str | None


class PaymentInfo(BaseModel):
    beforeExchangeAmount: str | None
    beforeExchangeCurrency: str | None
    reserveAmount: str | None
    reserveCurrency: str | None
    exchangeRate: str | None


class PayoutDetail(BaseModel):
    meta: Meta
    item: Payout
    info: PaymentInfo
    items: list[Statement]
    total: int
    nextCursor: str | None


class StatementDetail(BaseModel):
    meta: Meta
    item: Statement
    revenue: str | None
    fee: str | None
    adjustment: str | None
    paymentTime: str | None
    detailNet: str | None
    detailCount: int | None
    items: list[Transaction]
    total: int | None
    nextCursor: str | None


class TransactionDetail(BaseModel):
    meta: Meta
    item: Transaction
    parts: list[Part]
    linkedOrderId: str | None


class OrderDetail(BaseModel):
    meta: Meta
    item: Order
    items: list[Transaction]
    total: int
    nextCursor: str | None


class ComponentList(BaseModel):
    meta: Meta
    totals: list[Component]
    items: list[Component]
    total: int
    nextCursor: str | None


class PayoutList(BaseModel):
    meta: Meta
    items: list[Payout]
    total: int
    nextCursor: str | None


class StatementList(BaseModel):
    meta: Meta
    items: list[Statement]
    total: int
    nextCursor: str | None


class TransactionList(BaseModel):
    meta: Meta
    items: list[Transaction]
    total: int
    nextCursor: str | None


class OrderList(BaseModel):
    meta: Meta
    items: list[Order]
    total: int
    nextCursor: str | None


class HitList(BaseModel):
    meta: Meta
    items: list[Hit]
    total: int
    nextCursor: str | None


class DisplayParams(BaseModel):
    fx_snapshot_id: int | None = Field(default=None, ge=0, le=9223372036854775807, description="Snapshot from bootstrap. Zero denotes no cached FX.")
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    display_currency: Literal["CNY"] | None = Field(
        default=None, description="Convert money fields to CNY. Currency identifiers remain source keys."
    )


class WindowParams(DisplayParams):
    all_time: bool = Field(default=False, description="All observed dates. Omit start and end when true.")
    start: date | None = None
    end: date | None = None


class OverviewParams(WindowParams):
    shop_pk: str | None = Field(default=None, pattern="^[1-9][0-9]{0,18}$")
    as_of: datetime
    currency: str = Field(pattern="^[A-Z]{3}$")


class PayoutsParams(WindowParams):
    shop_pk: str | None = Field(default=None, pattern="^[1-9][0-9]{0,18}$")
    as_of: datetime
    currency: str = Field(pattern="^[A-Z]{3}$")
    limit: int | None = Field(default=None, ge=1, le=100)
    cursor: str | None = Field(default=None)
    direction: Literal["asc", "desc"] | None = Field(default=None)
    q: str | None = Field(default=None, min_length=1, max_length=128)
    status: Literal["PAID", "PROCESSING", "FAILED", "OTHER", "UNKNOWN"] | None = Field(
        default=None
    )
    check: (
        Literal[
            "MATCH",
            "AMOUNT_MISMATCH",
            "MISSING_AMOUNT",
            "CURRENCY_MISMATCH",
            "NO_BILLS",
            "INCOMPARABLE",
        ]
        | None
    ) = Field(default=None)
    sort: Literal["paidAt", "settlementAmount", "delta", "absDelta"] | None = Field(
        default=None
    )
    currency_basis: Literal["SETTLEMENT", "PAYMENT"] | None = Field(default=None)


class StatementsParams(WindowParams):
    shop_pk: str | None = Field(default=None, pattern="^[1-9][0-9]{0,18}$")
    as_of: datetime
    currency: str = Field(pattern="^[A-Z]{3}$")
    payout_id: str | None = Field(default=None, min_length=1, max_length=128)
    limit: int | None = Field(default=None, ge=1, le=100)
    cursor: str | None = Field(default=None)
    direction: Literal["asc", "desc"] | None = Field(default=None)
    q: str | None = Field(default=None, min_length=1, max_length=128)
    status: Literal["PAID", "PROCESSING", "FAILED", "OTHER", "UNKNOWN"] | None = Field(
        default=None
    )
    check: (
        Literal[
            "MATCH",
            "AMOUNT_MISMATCH",
            "MISSING_AMOUNT",
            "UNVERIFIED",
            "NO_DETAILS",
            "COUNT_MISMATCH",
            "BILL_ISSUE",
        ]
        | None
    ) = Field(default=None)
    link: Literal["LINKED", "WAITING", "NO_REFERENCE"] | None = Field(default=None)
    sort: Literal["statementTime", "net", "delta"] | None = Field(default=None)


class PayoutParams(DisplayParams):
    shop_pk: str = Field(pattern="^[1-9][0-9]{0,18}$")
    as_of: datetime
    payout_id: str = Field(min_length=1, max_length=128)
    limit: int | None = Field(default=None, ge=1, le=100)
    cursor: str | None = Field(default=None)


class StatementParams(DisplayParams):
    shop_pk: str = Field(pattern="^[1-9][0-9]{0,18}$")
    as_of: datetime
    statement_id: str = Field(min_length=1, max_length=128)
    limit: int | None = Field(default=None, ge=1, le=100)
    cursor: str | None = Field(default=None)


class TransactionParams(DisplayParams):
    shop_pk: str = Field(pattern="^[1-9][0-9]{0,18}$")
    as_of: datetime
    statement_id: str = Field(min_length=1, max_length=128)
    transaction_id: str = Field(min_length=1, max_length=128)


class LookupParams(DisplayParams):
    shop_pk: str | None = Field(default=None, pattern="^[1-9][0-9]{0,18}$")
    as_of: datetime
    q: str = Field(min_length=1, max_length=128)
    entity: Literal["PAYOUT", "STATEMENT", "ORDER", "TRANSACTION"] | None = Field(
        default=None
    )
    limit: int | None = Field(default=None, ge=1, le=100)
    cursor: str | None = Field(default=None)


class OrdersParams(WindowParams):
    shop_pk: str | None = Field(default=None, pattern="^[1-9][0-9]{0,18}$")
    as_of: datetime
    currency: str = Field(pattern="^[A-Z]{3}$")
    payout_id: str | None = Field(default=None, min_length=1, max_length=128)
    statement_id: str | None = Field(default=None, min_length=1, max_length=128)
    limit: int | None = Field(default=None, ge=1, le=100)
    cursor: str | None = Field(default=None)
    direction: Literal["asc", "desc"] | None = Field(default=None)
    q: str | None = Field(default=None, min_length=1, max_length=128)
    status: Literal["PAID", "PROCESSING", "MIXED", "OTHER", "INCOMPLETE"] | None = (
        Field(default=None)
    )
    sort: Literal["orderTime", "paidNet", "processingNet"] | None = Field(default=None)


class OrderParams(DisplayParams):
    shop_pk: str = Field(pattern="^[1-9][0-9]{0,18}$")
    as_of: datetime
    order_id: str = Field(min_length=1, max_length=128)
    currency: str = Field(pattern="^[A-Z]{3}$")
    include_adjustments: bool | None = Field(default=None)
    limit: int | None = Field(default=None, ge=1, le=100)
    cursor: str | None = Field(default=None)


class TransactionsParams(WindowParams):
    shop_pk: str | None = Field(default=None, pattern="^[1-9][0-9]{0,18}$")
    as_of: datetime
    currency: str = Field(pattern="^[A-Z]{3}$")
    payout_id: str | None = Field(default=None, min_length=1, max_length=128)
    statement_id: str | None = Field(default=None, min_length=1, max_length=128)
    limit: int | None = Field(default=None, ge=1, le=100)
    cursor: str | None = Field(default=None)
    direction: Literal["asc", "desc"] | None = Field(default=None)
    q: str | None = Field(default=None, min_length=1, max_length=128)
    status: Literal["PAID", "PROCESSING", "FAILED", "OTHER", "UNKNOWN"] | None = Field(
        default=None
    )
    type: str | None = Field(default=None)
    component_code: str | None = Field(default=None, min_length=1, max_length=128)
    nonzero: bool | None = Field(default=None)
    sort: Literal["statementTime", "net", "selectedAmount"] | None = Field(default=None)


class ComponentsParams(WindowParams):
    shop_pk: str | None = Field(default=None, pattern="^[1-9][0-9]{0,18}$")
    as_of: datetime
    currency: str = Field(pattern="^[A-Z]{3}$")
    payout_id: str | None = Field(default=None, min_length=1, max_length=128)
    statement_id: str | None = Field(default=None, min_length=1, max_length=128)
    limit: int | None = Field(default=None, ge=1, le=100)
    cursor: str | None = Field(default=None)
    direction: Literal["asc", "desc"] | None = Field(default=None)
    q: str | None = Field(default=None, min_length=1, max_length=128)
    category: str | None = Field(default=None)
    nonzero: bool | None = Field(default=None)
    sort: Literal["sourceOrder", "paid", "processing", "nonzeroCount"] | None = Field(
        default=None
    )
