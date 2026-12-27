# salzol-collect

Nightly collector of Israeli supermarket price-transparency files (stores, prices, promotions),
published under the Food Act, with a dated price history. The whole daily job runs on a server in Israel
(`server/`): GitHub only stores the code and the finished site. The GitHub Actions workflows are switched off.

## The server

`server/install.sh` prepares a fresh Ubuntu 24.04 server (2 GB memory, 30 GB disk) and starts nothing. Setup in Hebrew:
`server/README-he.md`. `salzol on` starts the daily run (07:47, and 12:30 when the morning did not publish), `salzol off` stops it.

| step | file | user |
| --- | --- | --- |
| site source (`release` of salzol-prices) and product order | `server/publish.py fetch` | salzol-push |
| collect, carry forward, export, trim, build the site | `server/daily.sh` | salzol-work |
| check against the live site, push to `site-live` and `nisayon` | `server/publish.py push` | salzol-push |
| result, log, product order, price history | `server/publish.py report` | salzol-push |

- Only salzol-push can read the GitHub key (a deploy key of salzol-prices, made on the server). It runs a fixed copy of
  `publish.py`, never code from the site, the collector or a package.
- The site is built from the branch `release` of salzol-prices, never from `main`. `release` moves only together with a
  version of the site that Adi approved (or back, together with a rollback); the server changes only the prices.
- A site is not published when its prices are not from today, when it lost 20% of the branches, 10% of the products or
  more than two chains, or when someone else published during the run. The live site then stays as it is.
- The run's result is in the private branch `server-state` of salzol-prices: `status.json`, `collect.log`, `order.json`,
  `history/`. A site built by hand must take `order.json` from there and save the new one there.
- All chains come from their own portals; the Kaggle dataset is not used. The last 30 `changes-*.db.gz` stay on the server.
- A new server gets the price history back with `server/history.py load <folder>`.
- Tests, none of which reaches a chain or GitHub: `python3 server/test/test_publish.py`, and a full run with the fake
  portals of `server/test/fake/`.

## Files

- `collect.py`: downloads each chain's files with [israeli-prices](https://github.com/rxradar/israeli-prices) (MIT) and loads them into `salzol.db`, by date and store.
- `kaggle_import.py`: chains that block servers outside Israel come from the daily
  [Open Israeli Supermarkets](https://www.kaggle.com/datasets/erlichsefi/israeli-supermarkets-2024) dataset
  by Sefi Erlich, licensed CC BY-NC-SA 3.0 IGO (credit required, non-commercial).
- `hourly.py`: adds the chains' update files of the day (changed prices and promotions) to the morning's collection.
  Not part of the server's daily run.
- `netiv.py`: Netiv Hased's portal, which israeli-prices does not cover.
- `export.py`: writes `site_data/` (prices per city, promotions, history).
- `prune.py`: after the export, saves today's changed rows as `changes-YYYY-MM-DD.db.gz` (a small permanent archive)
  and trims `salzol.db` to today's prices in full plus the history points (`hist_points`) that `export.py` adds each day.
