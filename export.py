"""
סל זול - export the latest prices for the website.
Writes site_data/:
  meta.json       date, counts
  stores.json     every branch: key, chain, name, city, address
  catalog.json    products sold in at least --min-stores branches
  city/<n>.json   prices by city: {barcode: {store_key: [price, updated_at]}}
  promos.json     promotions for the most common products
  history.json    daily median/min price for the most common products
Usage: python export.py [--date YYYY-MM-DD] [--min-stores 20]
"""
import argparse, json, os, re, sqlite3
HERE = os.path.dirname(os.path.abspath(__file__))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--min-stores", type=int, default=20)
    ap.add_argument("--promo-top", type=int, default=3000)
    ap.add_argument("--hist-top", type=int, default=3000)
    ap.add_argument("--hist-days", type=int, default=120)
    a = ap.parse_args()
    con = sqlite3.connect(os.path.join(HERE, "salzol.db"))
    day = a.date or con.execute("SELECT MAX(date) FROM prices").fetchone()[0]
    if not day:
        raise SystemExit("No prices in the database yet. Run collect.py first.")
    out = os.path.join(HERE, "site_data")
    os.makedirs(os.path.join(out, "city"), exist_ok=True)
    stores, city_of = [], {}
    for chain, sid, cname, sname, addr, city in con.execute(
            "SELECT chain_id, store_id, chain_name, store_name, address, city FROM stores"):
        key = f"{chain}-{sid}"
        city = (city or "").strip() or "לא ידוע"
        city_of[key] = city
        stores.append({"k": key, "chain": cname or chain, "name": sname, "city": city, "addr": addr})
    cat = [dict(zip(("code", "name", "brand", "qty", "unit", "w", "n"), r)) for r in con.execute("""
        SELECT p.barcode, p.name, p.manufacturer, p.qty, p.unit, p.weighted, COUNT(*) n FROM prices x JOIN products p ON p.barcode=x.barcode
        WHERE x.date=? GROUP BY p.barcode HAVING n>=? ORDER BY n DESC""", (day, a.min_stores))]
    keep = {c["code"] for c in cat}
    by_city = {}
    name_of = {c["code"]: (c["name"] or "") for c in cat}
    def first_word(n):
        w = re.findall(r"[\u0590-\u05FFA-Za-z]{2,}", n or "")
        return w[0] if w else ""
    for chain, sid, code, price, upd, iname in con.execute(
            "SELECT chain_id, store_id, barcode, price, updated_at, item_name FROM prices WHERE date=?", (day,)):
        if code not in keep:
            continue
        # short internal codes (fruit, vegetables, bakery) mean different things in different chains:
        # keep them only when the branch's own item name starts like the catalog name
        if (len(code) < 8 or code.startswith("729000000")) and first_word(iname) != first_word(name_of.get(code)):
            continue
        key = f"{chain}-{sid}"
        by_city.setdefault(city_of.get(key, "לא ידוע"), {}).setdefault(code, {})[key] = [price, upd]
    index = {}
    for i, (city, data) in enumerate(sorted(by_city.items())):
        fn = f"{i}.json"
        index[city] = fn
        with open(os.path.join(out, "city", fn), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    # promotions for the most common products: {barcode: {store_key: [description, min_qty, discounted_price, discount_rate, club, end]}}
    top = {c["code"] for c in cat[:a.promo_top]}
    promos = {}
    for chain, sid, desc, minq, dprice, drate, club, end, codes in con.execute(
            "SELECT chain_id, store_id, description, min_qty, discounted_price, discount_rate, club_id, end, barcodes FROM promos WHERE date=?", (day,)):
        if not codes:
            continue
        key = f"{chain}-{sid}"
        isclub = 0 if (club or "0").strip() in ("0", "") else 1
        for code in codes.split(","):
            if code in top:
                promos.setdefault(code, {})[key] = [desc, minq, dprice, drate, isclub, (end or "").strip()]
    json.dump(promos, open(os.path.join(out, "promos.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    # price history for the most common products: {barcode: {date: [median, min, stores]}}
    import datetime, statistics
    since = (datetime.date.fromisoformat(day) - datetime.timedelta(days=a.hist_days)).isoformat()
    hist = {}
    for c in cat[:a.hist_top]:
        by = {}
        for d, pr in con.execute("SELECT date, price FROM prices WHERE barcode=? AND date>=? AND price>0", (c["code"], since)):
            by.setdefault(d, []).append(pr)
        if by:
            hist[c["code"]] = {d: [round(statistics.median(v), 2), min(v), len(v)] for d, v in sorted(by.items())}
    json.dump(hist, open(os.path.join(out, "history.json"), "w", encoding="utf-8"), separators=(",", ":"))
    # shrinkflation: same barcode, same chain, a newer smaller package {barcode: [old_qty, new_qty, unit, since]}
    shrink = {}
    try:
        rows = con.execute("SELECT barcode, chain_id, qty, unit, first_seen FROM sizes WHERE barcode IN (SELECT barcode FROM sizes GROUP BY barcode, chain_id HAVING COUNT(*)>1) ORDER BY barcode, chain_id, first_seen").fetchall()
    except sqlite3.OperationalError:
        rows = []
    prev = {}
    for code, chain, q, unit, d in rows:
        k = (code, chain, unit)
        if k in prev and q < prev[k] * 0.98 and code in keep:
            shrink[code] = [prev[k], q, unit, d]
        prev[k] = q
    json.dump(shrink, open(os.path.join(out, "shrink.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump(stores, open(os.path.join(out, "stores.json"), "w", encoding="utf-8"), ensure_ascii=False)
    json.dump(cat, open(os.path.join(out, "catalog.json"), "w", encoding="utf-8"), ensure_ascii=False)
    json.dump({"date": day, "stores": len(stores), "products": len(cat), "cities": index},
              open(os.path.join(out, "meta.json"), "w", encoding="utf-8"), ensure_ascii=False)
    print(f"{day}: {len(stores)} branches, {len(cat)} products, {len(index)} cities -> {out}")

if __name__ == "__main__":
    main()
