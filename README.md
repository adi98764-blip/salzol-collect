# salzol-collect

Nightly collector of Israeli supermarket price-transparency files (stores, prices, promotions),
published under the Food Act. Runs on GitHub Actions and keeps a dated price history.

- `collect.py`: downloads each chain's files with [israeli-prices](https://github.com/rxradar/israeli-prices) (MIT) and loads them into `salzol.db`, by date and store.
- `kaggle_import.py`: chains that block servers outside Israel come from the daily
  [Open Israeli Supermarkets](https://www.kaggle.com/datasets/erlichsefi/israeli-supermarkets-2024) dataset
  by Sefi Erlich, licensed CC BY-NC-SA 3.0 IGO (credit required, non-commercial).
- `export.py`: writes `site_data/` (prices per city, promotions, history).
- Output is attached to the `history` release: the database as dated parts under 2 GiB each, and `site_data.tgz`.

Manual run: Actions → collect-prices → Run workflow.
