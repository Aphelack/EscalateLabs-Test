"""ECB FX rate fetching and date-fallback resolution via Frankfurter API."""

from bisect import bisect_right
from datetime import date, timedelta
from decimal import Decimal
import json
from typing import Callable
import urllib.request

from .models import KNOWN_CURRENCIES

FRANKFURTER_BASE_URL = "https://api.frankfurter.dev/v1"
NON_USD_CURRENCIES = tuple(sorted(KNOWN_CURRENCIES - {"USD"}))


def fetch_frankfurter_rates(
    start_date: date,
    end_date: date,
    *,
    base_url: str = FRANKFURTER_BASE_URL,
) -> dict[str, dict[str, Decimal]]:
    """Fetch USD-based ECB rates for a date range in a single HTTP request."""
    symbols = ",".join(NON_USD_CURRENCIES)
    url = f"{base_url.rstrip('/')}/{start_date.isoformat()}..{end_date.isoformat()}?base=USD&symbols={symbols}"
    req = urllib.request.Request(url, headers={"User-Agent": "ledger-cli/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    rates_by_date: dict[str, dict[str, Decimal]] = {}
    for date_str, quotes in data.get("rates", {}).items():
        parsed_quotes: dict[str, Decimal] = {}
        for currency, per_usd in quotes.items():
            # Frankfurter with base=USD returns units of currency per 1 USD; invert for USD per 1 unit.
            parsed_quotes[currency] = Decimal("1") / Decimal(str(per_usd))
        rates_by_date[date_str] = parsed_quotes
    return rates_by_date


class FxRateResolver:
    """Caches ECB rates for a run and resolves weekend/holiday gaps backward."""

    def __init__(
        self,
        rates_by_date: dict[str, dict[str, Decimal]] | None = None,
        *,
        fetcher: Callable[[date, date], dict[str, dict[str, Decimal]]] = fetch_frankfurter_rates,
        lookback_days: int = 14,
    ) -> None:
        self._fetcher = fetcher
        self._lookback_days = lookback_days
        self._rates_by_date: dict[str, dict[str, Decimal]] = dict(rates_by_date or {})
        self._sorted_dates: list[str] = sorted(self._rates_by_date)
        self.http_calls = 0

    def preload(self, trade_dates: list[date]) -> None:
        """Fetch the full non-USD date range in at most one HTTP call."""
        if not trade_dates or self._sorted_dates:
            return
        min_date = min(trade_dates) - timedelta(days=self._lookback_days)
        max_date = max(trade_dates)
        self._rates_by_date = self._fetcher(min_date, max_date)
        self._sorted_dates = sorted(self._rates_by_date)
        self.http_calls += 1

    def resolve(self, currency: str, utc_date: date) -> tuple[Decimal, str]:
        """Return (fx_rate_usd_per_unit, fx_date_iso) for the given currency and UTC date."""
        date_str = utc_date.isoformat()
        if currency == "USD":
            return Decimal("1"), date_str

        if not self._sorted_dates:
            self.preload([utc_date])

        idx = bisect_right(self._sorted_dates, date_str) - 1
        if idx < 0:
            raise LookupError(f"No ECB FX rate available on or before {date_str}")

        for pos in range(idx, -1, -1):
            candidate_date = self._sorted_dates[pos]
            rate = self._rates_by_date[candidate_date].get(currency)
            if rate is not None:
                return rate, candidate_date

        raise LookupError(f"No ECB FX rate for {currency} on or before {date_str}")
