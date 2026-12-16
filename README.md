# salzol-collect

Nightly collector of Israeli supermarket price-transparency files (stores, prices, promotions),
published under the Food Act. Runs on GitHub Actions and keeps a dated price history.

- `collect.py`: downloads each chain's files with [israeli-prices](https://github.com/rxradar/israeli-prices) (MIT) and loads them into `salzol.db`, by date and store.
- `kaggle_import.py`: chains that block servers outside Israel come from the daily
  [Open Israeli Supermarkets](https://www.kaggle.com/datasets/erlichsefi/israeli-supermarkets-2024) dataset
  by Sefi Erlich, licensed CC BY-NC-SA 3.0 IGO (credit required, non-commercial).
- `hourly.py`: every hour during the day, adds the chains' update files (changed prices and promotions) to the
  morning's collection and saves new site data (workflow `hourly-prices`). Runs only when the secret `IL_PROXY` exists.
- `netiv.py`: Netiv Hased's portal, which israeli-prices does not cover.
- `server/`: the Israeli server (a small private proxy, `IL_PROXY`). With it, every chain comes from its own portal
  and `kaggle_import.py` is no longer used. Setup in Hebrew: `server/README-he.md`.
- `export.py`: writes `site_data/` (prices per city, promotions, history).
- `prune.py`: after the export, saves today's changed rows as `changes-YYYY-MM-DD.db.gz` (a small permanent archive)
  and trims `salzol.db` to today's prices in full plus the history points (`hist_points`) that `export.py` adds each day.
- Output is attached to the `history` release: the working database as dated parts under 2 GiB each, one
  `changes-*.db.gz` per day, and `site_data.tgz`.

Manual run: Actions → collect-prices → Run workflow.
