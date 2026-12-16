"""
סל זול - keep the daily history small.

The database used to keep every price of every branch for every day (about 900 MB compressed a day), and each
collection downloaded and uploaded all of it again. After export.py this script:
  1. writes changes-YYYY-MM-DD.db.gz: only today's rows that are new or differ from the same branch's previous
     day (prices and promotions). Kept in the release as a permanent, small archive; the daily run never downloads it.
  2. trims salzol.db to what the next run needs:
       - today's prices and promotions in full (the next run compares against them),
       - the history points that export.py keeps in hist_points (one small row per product and day),
         for the last --keep-days days,
       - stores, products, sizes and runs as they are.
Must run after export.py: export.py turns each new day into history points before its raw prices go.

Usage: python prune.py [--db salzol.db] [--out .] [--keep-days 400]
"""
import argparse, datetime as dt, gzip, os, shutil, sqlite3

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "salzol.db"))
    ap.add_argument("--out", default=".")
    ap.add_argument("--keep-days", type=int, default=400)   # history points to keep (export.py shows 120 days)
    a = ap.parse_args()

    con = sqlite3.connect(a.db)
    day = con.execute("SELECT MAX(date) FROM prices").fetchone()[0]
    if not day:
        print("no prices, nothing to prune"); return
    prev = con.execute("SELECT MAX(date) FROM prices WHERE date<?", (day,)).fetchone()[0]
    before = os.path.getsize(a.db)

    # 1. today's changes, into a separate small database
    path = os.path.join(a.out, f"changes-{day}.db")
    if os.path.exists(path):
        os.remove(path)
    con.execute("ATTACH ? AS ch", (path,))
    for t in ("prices", "promos"):
        sql = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()[0]
        con.execute(sql.replace(f"CREATE TABLE {t}", f"CREATE TABLE ch.{t}").replace(f"CREATE TABLE IF NOT EXISTS {t}", f"CREATE TABLE ch.{t}"))
    con.execute("""INSERT INTO ch.prices SELECT t.* FROM prices t LEFT JOIN prices p
        ON p.date=? AND p.chain_id=t.chain_id AND p.store_id=t.store_id AND p.barcode=t.barcode
        WHERE t.date=? AND (p.barcode IS NULL OR p.price IS NOT t.price OR p.updated_at IS NOT t.updated_at)""", (prev, day))
    con.execute("""INSERT INTO ch.promos SELECT t.* FROM promos t LEFT JOIN promos p
        ON p.date=? AND p.chain_id=t.chain_id AND p.store_id=t.store_id AND p.promo_id=t.promo_id
        WHERE t.date=? AND (p.promo_id IS NULL OR p.end IS NOT t.end OR p.discounted_price IS NOT t.discounted_price
              OR p.discount_rate IS NOT t.discount_rate OR p.barcodes IS NOT t.barcodes)""", (prev, day))
    n_ch = con.execute("SELECT COUNT(*) FROM ch.prices").fetchone()[0]
    n_cp = con.execute("SELECT COUNT(*) FROM ch.promos").fetchone()[0]
    n_all = con.execute("SELECT COUNT(*) FROM prices WHERE date=?", (day,)).fetchone()[0]
    con.commit()
    con.execute("DETACH ch")
    with open(path, "rb") as f, gzip.open(path + ".gz", "wb", compresslevel=6) as g:
        shutil.copyfileobj(f, g)
    os.remove(path)

    # 2. trim the working database
    since = (dt.date.fromisoformat(day) - dt.timedelta(days=a.keep_days)).isoformat()
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "hist_points" not in have:
        raise SystemExit("no hist_points table: run export.py first, or the older days would be lost")
    missing = con.execute("SELECT COUNT(DISTINCT date) FROM prices WHERE date NOT IN (SELECT DISTINCT date FROM hist_points) "
                          "AND date NOT IN (SELECT date FROM hist_skipped)").fetchone()[0]
    if missing:
        raise SystemExit(f"{missing} day(s) of prices have no history points yet: run export.py first")
    con.execute("DELETE FROM prices WHERE date<?", (day,))
    con.execute("DELETE FROM hist_points WHERE date<?", (since,))
    con.execute("DELETE FROM promos WHERE date<?", (day,))
    if "loaded_files" in have:  # names of the full files collect.py loaded (hourly.py skips them); only today's matter
        con.execute("DELETE FROM loaded_files WHERE date<?", (day,))
    con.commit()
    con.execute("VACUUM")
    con.close()
    after = os.path.getsize(a.db)
    mb = lambda b: f"{b / 1048576:.0f}MB"
    print(f"{day}: {n_ch:,} of {n_all:,} price rows changed since {prev}, {n_cp:,} promotion rows -> "
          f"{os.path.basename(path)}.gz ({mb(os.path.getsize(path + '.gz'))}); salzol.db {mb(before)} -> {mb(after)}")

if __name__ == "__main__":
    main()
