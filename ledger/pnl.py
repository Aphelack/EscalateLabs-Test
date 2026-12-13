"""Deduplication, USD enrichment, and cross-broker FIFO P&L computation."""

from collections import defaultdict, deque
from dataclasses import dataclass
from decimal import Decimal

from .fx import FxRateResolver
from .models import Anomaly, LedgerEntry, PnlSummary, RawTrade


@dataclass
class _Lot:
    quantity: Decimal
    price_usd: Decimal


def deduplicate_trades(trades: list[RawTrade]) -> tuple[list[RawTrade], list[Anomaly]]:
    """Keep first trade per (broker, ticker, side, qty, price) within 1 second."""
    kept: list[RawTrade] = []
    anomalies: list[Anomaly] = []
    seen_timestamps: dict[tuple[str, str, str, Decimal, Decimal], list] = defaultdict(list)

    for trade in trades:
        key = (trade.broker, trade.ticker, trade.side, trade.quantity, trade.price)
        is_duplicate = any(
            abs((trade.executed_at - prev_dt).total_seconds()) <= 1.0
            for prev_dt in seen_timestamps[key]
        )
        if is_duplicate:
            anomalies.append(
                Anomaly(
                    source_file=trade.source_file,
                    source_row=trade.source_row,
                    reason="duplicate",
                    raw=trade.raw,
                )
            )
        else:
            seen_timestamps[key].append(trade.executed_at)
            kept.append(trade)

    return kept, anomalies


def enrich_with_fx(trades: list[RawTrade], fx_resolver: FxRateResolver) -> list[LedgerEntry]:
    """Convert trade prices/fees to USD and sort into canonical ledger order."""
    non_usd_dates = [t.executed_at.date() for t in trades if t.currency != "USD"]
    fx_resolver.preload(non_usd_dates)

    entries: list[LedgerEntry] = []
    for trade in trades:
        fx_rate, fx_date = fx_resolver.resolve(trade.currency, trade.executed_at.date())
        entries.append(
            LedgerEntry(
                trade_id=trade.trade_id,
                broker=trade.broker,
                executed_at_utc=trade.executed_at_utc,
                ticker=trade.ticker,
                side=trade.side,
                quantity=trade.quantity,
                price=trade.price,
                currency=trade.currency,
                fee=trade.fee,
                price_usd=trade.price * fx_rate,
                fee_usd=trade.fee * fx_rate,
                fx_rate=fx_rate,
                fx_date=fx_date,
                source_file=trade.source_file,
                source_row=trade.source_row,
                raw=trade.raw,
            )
        )

    entries.sort(key=lambda e: (e.executed_at_utc, e.trade_id))
    return entries


def compute_fifo_pnl(entries: list[LedgerEntry]) -> tuple[list[PnlSummary], list[Anomaly]]:
    """Compute FIFO realized P&L per ticker across all brokers in ledger order."""
    lots_by_ticker: dict[str, deque[_Lot]] = defaultdict(deque)
    stats: dict[str, dict[str, Decimal | int]] = {}
    anomalies: list[Anomaly] = []

    for entry in entries:
        ticker_stats = stats.setdefault(
            entry.ticker,
            {
                "buys": 0,
                "sells": 0,
                "quantity_bought": Decimal("0"),
                "quantity_sold": Decimal("0"),
                "matched_sold": Decimal("0"),
                "gross_pnl": Decimal("0"),
                "fees_usd": Decimal("0"),
            },
        )
        ticker_stats["fees_usd"] = ticker_stats["fees_usd"] + entry.fee_usd  # type: ignore[operator]

        if entry.side == "BUY":
            ticker_stats["buys"] = int(ticker_stats["buys"]) + 1
            ticker_stats["quantity_bought"] = ticker_stats["quantity_bought"] + entry.quantity  # type: ignore[operator]
            lots_by_ticker[entry.ticker].append(_Lot(quantity=entry.quantity, price_usd=entry.price_usd))
            continue

        ticker_stats["sells"] = int(ticker_stats["sells"]) + 1
        ticker_stats["quantity_sold"] = ticker_stats["quantity_sold"] + entry.quantity  # type: ignore[operator]

        remaining = entry.quantity
        lots = lots_by_ticker[entry.ticker]
        while remaining > 0 and lots:
            lot = lots[0]
            matched = min(remaining, lot.quantity)
            ticker_stats["matched_sold"] = ticker_stats["matched_sold"] + matched  # type: ignore[operator]
            ticker_stats["gross_pnl"] = ticker_stats["gross_pnl"] + matched * (entry.price_usd - lot.price_usd)  # type: ignore[operator]
            lot.quantity -= matched
            remaining -= matched
            if lot.quantity == 0:
                lots.popleft()

        if remaining > 0:
            anomalies.append(
                Anomaly(
                    source_file=entry.source_file,
                    source_row=entry.source_row,
                    reason="sell_exceeds_holdings",
                    raw=entry.raw,
                )
            )

    summaries: list[PnlSummary] = []
    for ticker in sorted(stats):
        s = stats[ticker]
        qty_bought = s["quantity_bought"]
        matched_sold = s["matched_sold"]
        gross_pnl = s["gross_pnl"]
        fees_usd = s["fees_usd"]
        assert isinstance(qty_bought, Decimal)
        assert isinstance(matched_sold, Decimal)
        assert isinstance(gross_pnl, Decimal)
        assert isinstance(fees_usd, Decimal)
        summaries.append(
            PnlSummary(
                ticker=ticker,
                buys=int(s["buys"]),
                sells=int(s["sells"]),
                quantity_bought=qty_bought,
                quantity_sold=s["quantity_sold"],  # type: ignore[arg-type]
                realized_pnl_usd=gross_pnl - fees_usd,
                fees_usd=fees_usd,
                open_quantity=qty_bought - matched_sold,
            )
        )

    return summaries, anomalies
