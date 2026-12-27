"""Keep yesterday's prices for stores that published nothing today.

On Shabbat and holidays many chains publish no new files (19.12: 24 of 31 chains, Rami Levy 59 of 99 stores),
and a store with no rows today disappeared from the site until the chains published again. Here every store
that had prices on the previous collected day and has none today gets those rows copied to today, unchanged:
the same price and the same updated_at, so the site still shows when the chain last updated it, and export.py
does not count a copied day as a new point in the price history. Only stores updated in the last 7 days are
carried, so a branch that really closed drops out (export.py also hides branches a month older than their chain).
"""
import datetime as dt, os, sqlite3, sys

HERE = os.environ.get("SALZOL_DATA") or os.path.dirname(os.path.abspath(__file__))
MAX_AGE_DAYS = 7

def carry(con, day):
    prev = con.execute("SELECT MAX(date) FROM prices WHERE date<?", (day,)).fetchone()[0]
    if not prev:
        return prev, 0, 0
    limit = (dt.date.fromisoformat(day) - dt.timedelta(days=MAX_AGE_DAYS)).isoformat()
    todo = con.execute("""
        SELECT p.chain_id, p.store_id FROM prices p WHERE p.date=?
        GROUP BY p.chain_id, p.store_id HAVING MAX(COALESCE(p.updated_at,'')) >= ?
        EXCEPT SELECT chain_id, store_id FROM prices WHERE date=?""", (prev, limit, day)).fetchall()
    rows = 0
    for chain, sid in todo:
        rows += con.execute("""INSERT OR IGNORE INTO prices
            SELECT ?, chain_id, store_id, barcode, item_name, price, unit_price, updated_at FROM prices
            WHERE date=? AND chain_id=? AND store_id=?""", (day, prev, chain, sid)).rowcount
        con.execute("""INSERT OR IGNORE INTO promos
            SELECT ?, chain_id, store_id, promo_id, description, start, end, min_qty, max_qty, discounted_price,
                   discount_rate, min_purchase, club_id, coupon, barcodes, reward_type FROM promos
            WHERE date=? AND chain_id=? AND store_id=? AND (end IS NULL OR end='' OR end>=?)""",
            (day, prev, chain, sid, day))
    con.commit()
    return prev, len(todo), rows

def main():
    day = sys.argv[1] if len(sys.argv) > 1 else dt.date.today().isoformat()
    con = sqlite3.connect(os.path.join(HERE, "salzol.db"))
    if not con.execute("SELECT 1 FROM prices WHERE date=? LIMIT 1", (day,)).fetchone():
        print(f"no prices collected on {day}: nothing to carry"); return
    prev, stores, rows = carry(con, day)
    print(f"carried {stores} stores ({rows} prices) from {prev} to {day}")

if __name__ == "__main__":
    main()
