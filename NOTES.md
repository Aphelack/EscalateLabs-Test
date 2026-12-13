# Notes

## Assumptions Forced by the Data

- **Blank lines in CSVs (`broker_a.csv` lines 36–37)**: Because `reason` is restricted to the nine documented anomaly codes (with no `blank_line` code), empty lines are skipped rather than logged, while still counting toward physical line numbers (`source_row`).
- **Encoding and normalization**: `broker_a.csv` carries a UTF-8 BOM (`\xef\xbb\xbf`), stripped via `utf-8-sig`. `broker_b.csv` contains stray spaces, lowercase instruments (` sap.de `), and exchange suffixes (`.NL`, `.DE`, `.CH`, `.PL`, `.US`); tickers are trimmed, uppercased, and stripped of suffixes so cross-broker positions (`AAPL` and `AAPL.US`) share one FIFO queue.
- **EU numeric format (`broker_b.csv`)**: Space thousands separators (`1 179,46`) are removed and decimal commas replaced with `.` before `Decimal` parsing.
- **JSON fills and UTC date boundaries (`broker_c.json`)**: `raw` in `anomalies.csv` serializes the fill JSON object; order-level fields (`symbol`, `side`, `currency`) are validated per fill. Timestamp offsets (`+02:00`) can cross UTC midnight (`2026-05-05T00:40:00+02:00` -> `2026-05-04T22:40:00Z`), so FX lookups always use the UTC date.
- **Deduplication order**: Rows are deduplicated in source order per `(broker, ticker, side, quantity, price)` within 1 second (`abs(dt1 - dt2) <= 1s`), keeping the first occurrence and logging every subsequent match (exact copies `A-8`, `A-43`, `A-49`, `C-7`, and 1-second offsets `C-9`, `C-10`).
- **FX range request & inversion**: A single HTTP call fetches `https://api.frankfurter.dev/v1/{min-14d}..{max}?base=USD&symbols=EUR,PLN,CHF,GBP`, inverting quotes (`1 / quote`) with `Decimal` precision and falling back to the latest prior ECB date on weekends/holidays (`2026-04-06` Easter Monday -> `2026-04-02`, `2026-04-11` Saturday -> `2026-04-10`). Intermediate values stay unrounded until CSV serialization.
- **Short-sell FIFO (`sell_exceeds_holdings`)**: `C-13` (`TSLA` SELL 50 vs. 30 held) stays in `ledger.csv` and `quantity_sold`, is flagged in `anomalies.csv`, and leaves the unmatched 20 shares out of realized P&L so later `TSLA` buys remain in `open_quantity`.

## What I Would Do Next

- Persist a local FX cache file (with a refresh flag) to make repeated runs deterministic and offline-capable.
- Validate header column names and support configurable broker mappings/multiple files per broker.
- Add structured logging/exit-status options (`--strict` on anomalies) and support split/short-lot accounting if short sales become intentional.

## Time Spent

~45 minutes across data exploration (`view.ipynb`), CLI implementation, unit tests, and output verification.
