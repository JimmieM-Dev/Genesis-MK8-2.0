# Genesis-MK8-2.0

A free, self-hosted trading analytics dashboard inspired by Tradezella.

Upload your MT5 / broker CSV or XLSX trade history and get KPIs, a cumulative
P&L chart, a trading-day calendar, a "Zella Score", session and symbol
breakdowns, drawdown, Sharpe ratio and more.

## What's new in MK8-2.0

The big upgrade over the original `Genesis` app:

- **Persistent storage.** Trades are saved to a local SQLite database
  (`data/genesis.db`), so you never have to re-upload the same history after a
  restart.
- **Incremental imports.** Re-upload a broker statement against an existing
  account and only the new trades get added — duplicates are ignored
  automatically (deduped by account + ticket + open time).
- **Add trades by hand.** A sidebar form lets you log a single trade without
  a CSV.
- **Manage your data.** Rename an account, clear its trades, delete it, or
  export everything as CSV from the "Manage Data" panel.

## Running it locally

```bash
pip install -r requirements.txt
streamlit run Genesis.py
```

Then open http://localhost:8501.

On Codespaces / Dev Containers the included `.devcontainer/devcontainer.json`
will install dependencies and launch the app automatically.

## Where is my data?

All trades live in a single SQLite file at `data/genesis.db` (relative to
`Genesis.py`). To store it somewhere else, set the `GENESIS_DB_PATH` environment
variable before launching Streamlit:

```bash
GENESIS_DB_PATH=/path/to/my/genesis.db streamlit run Genesis.py
```

The `data/` folder and any `*.db` files are git-ignored — your trade history
never gets committed.

## Supported input formats

The importer is format-agnostic. It understands common column names (Ticket /
Position ID, Symbol / Instrument, Time / Open Time / Close Date, Action / Type,
Lots / Volume / Size, Price / Entry Price, Close Price / Exit Price, Swap /
Commission, Profit / PnL / Net). If your broker uses something custom, most
columns will still auto-map; anything missing (like exit price) will be
computed from the rows that are present.

## Project layout

```
Genesis.py      # Streamlit dashboard (KPIs, charts, filters, uploaders)
storage.py      # SQLite persistence layer
requirements.txt
.devcontainer/  # Codespaces/dev-container setup
data/           # SQLite database (git-ignored, auto-created on first run)
```

## License

MIT.
