"""
סל זול - export the latest prices for the website.
Writes site_data/:
  meta.json       date, counts
  stores.json     every branch: key, chain, name, city, address (+ "eilat": 1 for branches in Eilat, no VAT)
  catalog.json    products sold in at least --min-stores branches
  city/<n>.json   prices by city: {barcode: {store_key: [price, updated_at]}}
  promos.json     promotions for the most common products
  promos_extra.json  what promos.json leaves out: RewardType per promotion row, Eilat branch keys
  history.json    daily median/min price for the most common products (days without new data are left out)
Usage: python export.py [--date YYYY-MM-DD] [--min-stores 20]
"""
import argparse, datetime, json, os, re, sqlite3
HERE = os.environ.get("SALZOL_DATA") or os.path.dirname(os.path.abspath(__file__))
# Eilat is a VAT-free area: its branches sell at about price/1.18, which looks like a deal next to the rest of
# the chain. The Stores files have no VAT field; the city (CBS code 2600 or the name) is the only source.
EILAT_CITY = {"2600", "אילת"}
# A branch whose newest price update is this much older than the chain's typical branch is most likely closed:
# some portals (Super Sapir on Bina) publish a fresh-dated PriceFull every day for branches that closed months
# ago, so the file-age rule in collect.py does not catch them. Same rule as the data check's report.
STALE_BRANCH_DAYS = 30

def upd_day(u, _memo={}):
    """The date of a price update time, whatever the chain's format ("2026-12-12T01:31", "2026/12/12 ...",
    "20261212...", "12/12/2026 ..."); None when there is none."""
    if not u:
        return None
    u = str(u)
    k = u[:10]
    if k not in _memo:
        m = re.match(r"(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})", k)
        if m:
            v = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        else:
            m = re.match(r"(\d{2})[-/.](\d{2})[-/.](\d{4})", k)
            v = f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None
        try:
            datetime.date.fromisoformat(v) if v else None
        except ValueError:
            v = None
        _memo[k] = v
    return _memo[k]

def stale_branches(newest, days=STALE_BRANCH_DAYS):
    """{branch: newest update day} -> {branch: newest update day} of the branches that are `days` or more older
    than the median branch of their chain. Relative to the chain, because some chains rarely touch update times."""
    by_chain, out = {}, {}
    for k, d in newest.items():
        by_chain.setdefault(k.split("-")[0], []).append((d, k))
    for lst in by_chain.values():
        if len(lst) < 3:
            continue
        lst.sort()
        lim = (datetime.date.fromisoformat(lst[len(lst) // 2][0]) - datetime.timedelta(days=days)).isoformat()
        out.update({k: d for d, k in lst if d < lim})
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--min-stores", type=int, default=20)
    ap.add_argument("--promo-top", type=int, default=3000)
    ap.add_argument("--hist-top", type=int, default=3000)
    ap.add_argument("--hist-days", type=int, default=120)
    ap.add_argument("--hist-track", type=int, default=10000)  # products whose daily points are kept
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
        st = {"k": key, "chain": cname or chain, "name": sname, "city": city, "addr": addr}
        # the city field, or (no city) "אילת" as a word in the branch name ("אינטרנט אילת"; not "אח\"י אילת" streets)
        if city in EILAT_CITY or (city == "לא ידוע" and re.search(r"(^|\s)אילת(\s|$)", sname or "")):
            st["eilat"] = 1
        stores.append(st)
    cat = [dict(zip(("code", "name", "brand", "qty", "unit", "w", "n"), r)) for r in con.execute("""
        SELECT p.barcode, p.name, p.manufacturer, p.qty, p.unit, p.weighted, COUNT(*) n FROM prices x JOIN products p ON p.barcode=x.barcode
        WHERE x.date=? GROUP BY p.barcode HAVING n>=? ORDER BY n DESC""", (day, a.min_stores))]
    keep = {c["code"] for c in cat}
    name_of = {c["code"]: (c["name"] or "") for c in cat}
    def first_word(n):
        w = re.findall(r"[\u0590-\u05FFA-Za-z]{2,}", n or "")
        return w[0] if w else ""
    # One branch at a time, then one city at a time: all the cities together need about 4 GB of memory, more than a
    # small server has. The branches of a city are read in (chain, store) order, the order of the prices table.
    branches = con.execute("SELECT DISTINCT chain_id, store_id FROM prices WHERE date=? ORDER BY chain_id, store_id", (day,)).fetchall()
    def branch_rows(chain, sid):
        for code, price, upd, iname in con.execute("SELECT barcode, price, updated_at, item_name FROM prices "
                "WHERE date=? AND chain_id=? AND store_id=? ORDER BY barcode", (day, chain, sid)):
            if code not in keep:
                continue
            # short internal codes (fruit, vegetables, bakery) mean different things in different chains:
            # keep them only when the branch's own item name starts like the catalog name
            if (len(code) < 8 or code.startswith("729000000")) and first_word(iname) != first_word(name_of.get(code)):
                continue
            yield code, price, upd
    newest = {}  # branch -> newest price update day, to find closed branches
    city_branches = {}  # only branches with at least one price that is kept
    for chain, sid in branches:
        key, new, some = f"{chain}-{sid}", "", False
        for _, _, upd in branch_rows(chain, sid):
            some = True
            u = upd_day(upd)
            if u and u > new:
                new = u
        if new:
            newest[key] = new
        if some:
            city_branches.setdefault(city_of.get(key, "לא ידוע"), []).append((key, chain, sid))
    stale = stale_branches(newest)
    if stale:
        print(f"  ! {len(stale)} branches left out, newest price {STALE_BRANCH_DAYS}+ days older than their chain "
              "(closed branch): " + ", ".join(f"{k} {d}" for k, d in sorted(stale.items())))
        city_branches = {c: [b for b in l if b[0] not in stale] for c, l in city_branches.items()}
    index = {}
    for i, city in enumerate(sorted(c for c, l in city_branches.items() if l)):
        fn = f"{i}.json"
        index[city] = fn
        data = {}
        for key, chain, sid in city_branches[city]:
            for code, price, upd in branch_rows(chain, sid):
                data.setdefault(code, {})[key] = [price, upd]
        with open(os.path.join(out, "city", fn), "w", encoding="utf-8") as f:
            sep = "{"
            for code, m in data.items():  # product by product: the text of a whole city is not held in memory
                f.write(f"{sep}{json.dumps(code)}:{json.dumps(m, ensure_ascii=False, separators=(',', ':'))}")
                sep = ","
            f.write("}")
    # promotions for the most common products: {barcode: {store_key: [description, min_qty, discounted_price, discount_rate, club, end]}}
    top = {c["code"] for c in cat[:a.promo_top]}
    # The 6-field rows stay as they are (build.py and the agents unpack exactly 6). What they leave out goes to
    # promos_extra.json: {"reward_chains": [chain ids whose files carry RewardType], "reward": {barcode: {store_key:
    # RewardType}} for every type other than "1" (1 = discounted price; a reward_chains branch missing here is 1),
    # "eilat": [Eilat branch keys]}. A chain not in reward_chains did not report RewardType (unknown, not 1).
    has_rt = any(r[1] == "reward_type" for r in con.execute("PRAGMA table_info(promos)"))
    promos, reward, rt_chains = {}, {}, set()
    same = {}  # one list for equal rows (most branches of a chain have the same promotion), to save memory
    for chain, sid, desc, minq, dprice, drate, club, end, codes, rt in con.execute(
            "SELECT chain_id, store_id, description, min_qty, discounted_price, discount_rate, club_id, end, barcodes, "
            + ("reward_type" if has_rt else "NULL") + " FROM promos WHERE date=?", (day,)):
        if not codes:
            continue
        key = f"{chain}-{sid}"
        if key in stale:
            continue
        isclub = 0 if (club or "0").strip() in ("0", "") else 1
        rt = str(rt).strip() if rt is not None else ""
        if rt:
            rt_chains.add(chain)
        row = (desc, minq, dprice, drate, isclub, (end or "").strip())
        for code in codes.split(","):
            if code in top:
                promos.setdefault(code, {})[key] = same.setdefault(row, list(row))
                if rt and rt != "1":
                    reward.setdefault(code, {})[key] = rt
                elif key in reward.get(code, {}):
                    del reward[code][key]  # the row kept in promos.json is a later, type-1 promotion
    json.dump(promos, open(os.path.join(out, "promos.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump({"reward_chains": sorted(rt_chains), "reward": {c: m for c, m in reward.items() if m},
               "eilat": sorted(s["k"] for s in stores if s.get("eilat"))},
              open(os.path.join(out, "promos_extra.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    # price history for the most common products: {barcode: {date: [index_price, min, stores]}}
    # Like for like: each day's move is the median change of the branches that sold the product on both days,
    # chained from the first day's median. A chain or branch that enters or leaves the data does not look like a
    # price change (a plain national median jumped whenever the mix of branches changed).
    # A day without a new collection (the portals or the Kaggle dataset served yesterday's files again, so every
    # branch has the same price and the same update time as on its previous day) is not a new point: it would show
    # "no change" for the day and push the real previous day out of the comparison. Such days are left out.
    # The points are kept in the table hist_points, one per product and day, and each run adds only the new days
    # (prune.py keeps just the newest day of raw prices, so older days cannot be recomputed). Points are tracked for
    # more products than history.json shows, so a product that climbs into the top has its past points.
    import statistics
    since = (datetime.date.fromisoformat(day) - datetime.timedelta(days=a.hist_days)).isoformat()
    con.executescript("""CREATE TABLE IF NOT EXISTS hist_points(barcode TEXT, date TEXT, level REAL, min REAL, stores INTEGER,
        PRIMARY KEY(barcode, date));
        CREATE TABLE IF NOT EXISTS hist_skipped(date TEXT PRIMARY KEY);""")
    done = {r[0] for r in con.execute("SELECT DISTINCT date FROM hist_points")} | {r[0] for r in con.execute("SELECT date FROM hist_skipped")}
    days = [r[0] for r in con.execute("SELECT DISTINCT date FROM prices WHERE date<=? ORDER BY date", (day,))]
    track = [c["code"] for c in cat[:a.hist_track]]
    def rows_of(code, d):
        now, upd = {}, {}
        for ch, sid, pr, up in con.execute("SELECT chain_id, store_id, price, updated_at FROM prices WHERE barcode=? AND date=? AND price>0", (code, d)):
            now[(ch, sid)] = pr
            upd[(ch, sid)] = up
        return now, upd
    for i, d in enumerate(days):
        if d in done:
            continue
        prev_d = days[i - 1] if i else None
        points, new_rows = [], 0
        for code in track:
            now, nu = rows_of(code, d)
            if not now:
                continue
            last = con.execute("SELECT level FROM hist_points WHERE barcode=? AND date<? ORDER BY date DESC LIMIT 1", (code, d)).fetchone()
            prev, pu = rows_of(code, prev_d) if prev_d else ({}, {})
            if prev_d is None or not prev:
                new_rows += 1  # a product's first day is new
            else:
                new_rows += sum(1 for k in now if k not in prev or now[k] != prev[k] or nu[k] != pu[k])
            if last is None or not prev:
                level = last[0] if last else statistics.median(now.values())
            else:
                level = last[0]
                common = [k for k in now if k in prev]
                if len(common) >= 10:
                    level *= statistics.median(now[k] / prev[k] for k in common)
            points.append((code, d, round(level, 4), min(now.values()), len(now)))
        if prev_d is not None and new_rows == 0:
            con.execute("INSERT OR IGNORE INTO hist_skipped VALUES(?)", (d,))  # a day without a new collection
        else:
            con.executemany("INSERT OR REPLACE INTO hist_points VALUES(?,?,?,?,?)", points)
        con.commit()
    dup_days = [r[0] for r in con.execute("SELECT date FROM hist_skipped WHERE date>=? ORDER BY date", (since,))]
    if dup_days:
        print("  ! history: no new data on " + ", ".join(dup_days) + " (same prices and update times as the day before), left out")
    hist = {}
    for code in [c["code"] for c in cat[:a.hist_top]]:
        h = {d: [round(lv, 2), mn, n] for d, lv, mn, n in con.execute(
            "SELECT date, level, min, stores FROM hist_points WHERE barcode=? AND date>=? ORDER BY date", (code, since))}
        if h:
            hist[code] = h
    json.dump(hist, open(os.path.join(out, "history.json"), "w", encoding="utf-8"), separators=(",", ":"))
    # shrinkflation: same barcode, same chain, a newer smaller package {barcode: [old_qty, new_qty, unit, since]}
    shrink = {}
    try:
        rows = con.execute("SELECT barcode, chain_id, qty, unit, first_seen FROM sizes WHERE barcode IN (SELECT barcode FROM sizes GROUP BY barcode, chain_id HAVING COUNT(*)>1) ORDER BY barcode, chain_id, first_seen").fetchall()
    except sqlite3.OperationalError:
        rows = []
    # Only a believable change: the same chain, at most a third smaller, seen for at least 3 days, and not
    # contradicted by a size written in the product's own name (a wrong size in one file is common).
    names = dict(con.execute("SELECT barcode, name FROM products"))
    num = lambda t: {float(x) for x in re.findall(r"\d+(?:\.\d+)?", (t or "").replace(",", "."))}
    settled = (datetime.date.fromisoformat(day) - datetime.timedelta(days=2)).isoformat()
    prev = {}
    for code, chain, q, unit, d in rows:
        k = (code, chain, unit)
        if k in prev and code in keep and prev[k] * 0.66 <= q < prev[k] * 0.98 and d <= settled:
            in_name = num(names.get(code))
            if not in_name or any(abs(x - q) <= max(0.5, q * 0.002) for x in in_name):
                shrink[code] = [prev[k], q, unit, d]
        prev[k] = q
    json.dump(shrink, open(os.path.join(out, "shrink.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump(stores, open(os.path.join(out, "stores.json"), "w", encoding="utf-8"), ensure_ascii=False)
    json.dump(cat, open(os.path.join(out, "catalog.json"), "w", encoding="utf-8"), ensure_ascii=False)
    json.dump({"date": day, "stores": len(stores), "products": len(cat), "cities": index,
               "stale_branches": stale, "history_skipped_days": dup_days},
              open(os.path.join(out, "meta.json"), "w", encoding="utf-8"), ensure_ascii=False)
    print(f"{day}: {len(stores)} branches, {len(cat)} products, {len(index)} cities -> {out}")

if __name__ == "__main__":
    main()
