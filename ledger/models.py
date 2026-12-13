"""Data models and shared constants for the ledger pipeline."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

KNOWN_CURRENCIES = frozenset({"USD", "EUR", "PLN", "CHF", "GBP"})

ANOMALY_REASONS = frozenset(
    {
        "duplicate",
        "bad_date",
        "missing_ticker",
        "non_positive_quantity",
        "non_positive_price",
        "unknown_currency",
        "bad_side",
        "unparseable_number",
        "sell_exceeds_holdings",
    }
)


@dataclass(frozen=True)
class RawTrade:
    """Validated trade parsed from a broker export before FX and dedup."""

    broker: str
    source_file: str
    source_row: int
    executed_at: datetime
    ticker: str
    side: str
    quantity: Decimal
    price: Decimal
    currency: str
    fee: Decimal
    raw: str

    @property
    def trade_id(self) -> str:
        return f"{self.broker}-{self.source_row}"

    @property
    def executed_at_utc(self) -> str:
        return self.executed_at.strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Anomaly:
    """Dropped or flagged input row."""

    source_file: str
    source_row: int
    reason: str
    raw: str


@dataclass(frozen=True)
class LedgerEntry:
    """Normalized trade enriched with USD FX conversion."""

    trade_id: str
    broker: str
    executed_at_utc: str
    ticker: str
    side: str
    quantity: Decimal
    price: Decimal
    currency: str
    fee: Decimal
    price_usd: Decimal
    fee_usd: Decimal
    fx_rate: Decimal
    fx_date: str
    source_file: str
    source_row: int
    raw: str


@dataclass(frozen=True)
class PnlSummary:
    """Per-ticker realized P&L and open position summary."""

    ticker: str
    buys: int
    sells: int
    quantity_bought: Decimal
    quantity_sold: Decimal
    realized_pnl_usd: Decimal
    fees_usd: Decimal
    open_quantity: Decimal
