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

Usage: python prune.py [--db salzol.db] [--out .] [--keep-days 400] [--no-vacuum]
"""
import argparse, datetime as dt, gzip, os, shutil, sqlite3

def mb(b):
    return f"{b / 1048576:.0f}MB"

def write_changes(con, path, day, prev):
    """Rows of `day` that are new or differ from `prev`, as path.gz."""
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
    con.commit()
    con.execute("DETACH ch")
    with open(path, "rb") as f, gzip.open(path + ".gz", "wb", compresslevel=6) as g:
        shutil.copyfileobj(f, g)
    os.remove(path)
    print(f"{day}: {n_ch:,} price rows changed since {prev}, {n_cp:,} promotion rows -> "
          f"{os.path.basename(path)}.gz ({mb(os.path.getsize(path + '.gz'))})")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(os.environ.get("SALZOL_DATA") or os.path.dirname(os.path.abspath(__file__)), "salzol.db"))
    ap.add_argument("--out", default=".")
    ap.add_argument("--keep-days", type=int, default=400)   # history points to keep (export.py shows 120 days)
    ap.add_argument("--no-vacuum", action="store_true",
                    help="leave the freed space inside salzol.db for the next day (VACUUM needs twice the file's size free)")
    a = ap.parse_args()

    con = sqlite3.connect(a.db)
    day = con.execute("SELECT MAX(date) FROM prices").fetchone()[0]
    if not day:
        print("no prices, nothing to prune"); return
    prev = con.execute("SELECT MAX(date) FROM prices WHERE date<?", (day,)).fetchone()[0]
    before = os.path.getsize(a.db)

    # 1. today's changes, into a separate small database
    path = os.path.join(a.out, f"changes-{day}.db")
    # a second run on the same day has no previous day left to compare with: keep the archive of the first run
    if prev or not os.path.exists(path + ".gz"):
        write_changes(con, path, day, prev)

    # 2. trim the working database
    since = (dt.date.fromisoformat(day) - dt.timedelta(days=a.keep_days)).isoformat()
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "hist_points" not in have:
        raise SystemExit("no hist_points table: run export.py first, or the older days would be lost")
    missing = con.execute("SELECT COUNT(DISTINCT date) FROM prices WHERE date NOT IN (SELECT DISTINCT date FROM hist_points) "
                          "AND date NOT IN (SELECT date FROM hist_skipped)").fetchone()[0]
    if missing:
        raise SystemExit(f"{missing} day(s) of prices have no history points yet: run export.py first")
    # store by store: one big delete keeps a copy of everything it touches on the disk until it ends
    for t in ("prices", "promos"):
        for d, chain, sid in con.execute(f"SELECT DISTINCT date, chain_id, store_id FROM {t} WHERE date<?", (day,)).fetchall():
            con.execute(f"DELETE FROM {t} WHERE date=? AND chain_id=? AND store_id=?", (d, chain, sid))
            con.commit()
    con.execute("DELETE FROM hist_points WHERE date<?", (since,))
    if "loaded_files" in have:  # names of the full files collect.py loaded (hourly.py skips them); only today's matter
        con.execute("DELETE FROM loaded_files WHERE date<?", (day,))
    con.commit()
    if not a.no_vacuum:
        con.execute("VACUUM")
    con.close()
    after = os.path.getsize(a.db)
    print(f"salzol.db {mb(before)} -> {mb(after)}")

if __name__ == "__main__":
    main()
