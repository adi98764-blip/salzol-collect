"""
סל זול - fill in the chains whose portals block servers outside Israel.

Seven chains (Carrefour/Yayno Bitan, Super-Pharm, Hazi Hinam, Victory, Mahsani Ashuk, Het Cohen,
Netiv Hased) answer only Israeli IP addresses, and our nightly run is on GitHub's servers abroad.
The Open Israeli Supermarkets project scrapes them every day from Israel and publishes the parsed
files as a public Kaggle dataset (erlichsefi/israeli-supermarkets-2024, CC BY-NC-SA 3.0 IGO:
credit "Open Israeli Supermarkets / Sefi Erlich", non-commercial). Downloading it needs no key.
This script loads those chains from the dataset into salzol.db, in the same tables as collect.py.

Usage: python kaggle_import.py [--date YYYY-MM-DD] [--chains NAME ...] [--max-promo-mb 600]
"""
import argparse, csv, datetime as dt, json, os, re, sqlite3, sys
import collect  # SCHEMA, num, upd_of, DB

DATASET = "erlichsefi/israeli-supermarkets-2024"
# scraper name -> folder and file suffix in the dataset
BLOCKED = {
    "YAYNO_BITAN_AND_CARREFOUR": ("yaynotbitanandcarrefour", "yayno_bitan_and_carrefour"),
    "SUPER_PHARM": ("superpharm", "super_pharm"),
    "HAZI_HINAM": ("hazihinam", "hazi_hinam"),
    "VICTORY_NEW_SOURCE": ("victorynewsource", "victory_new_source"),
    "MAHSANI_ASHUK_NEW_SOURCE": ("mahsaniashuknewsource", "mahsani_ashuk_new_source"),
    "HET_COHEN_NEW_SOURCE": ("hetcohennewsource", "het_cohen_new_source"),
    "NETIV_HASED": ("netivhased", "netiv_hased"),
}
# some store files leave the chain name empty
NAMES = {"HAZI_HINAM": "חצי חינם", "HET_COHEN_NEW_SOURCE": "ח. כהן", "YAYNO_BITAN_AND_CARREFOUR": "קרפור",
         "SUPER_PHARM": "סופר-פארם", "VICTORY_NEW_SOURCE": "ויקטורי", "MAHSANI_ASHUK_NEW_SOURCE": "מחסני השוק", "NETIV_HASED": "נתיב החסד"}
FILE_COLS = ("found_folder", "file_name", "chainid", "subchainid", "storeid", "bikoretno")
csv.field_size_limit(10 ** 9)

def clean(v):
    v = (v or "").strip()
    return "" if v in ("''", '""', "NO_BODY", "None", "nan") else v

def rows(path, fill=FILE_COLS):
    """The dataset leaves file-level columns empty after the first row of each file: carry them down."""
    last = {}
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            r = {k: clean(v) for k, v in r.items() if k}
            if r.get("file_name"):
                last = {k: r.get(k, "") for k in fill}
            else:
                for k in fill:
                    if not r.get(k): r[k] = last.get(k, "")
            yield r

def stamp(file_name):
    m = re.search(r"-(\d{8})-?(\d{4,6})?", file_name or "")
    return (m.group(1) + (m.group(2) or "")) if m else ""

# The dataset keeps every branch's last file, also of branches that closed long ago: older files are not today's price
MAX_FILE_AGE_DAYS = 5

def store_of(r):
    """The store id from the file name when it has one: Carrefour's converted branches (400-473) keep their old
    StoreId inside the file, and only the id in the file name matches the Stores file."""
    return collect.store_from_name(r.get("file_name")) or (r.get("storeid") or "").lstrip("0") or "0"

def newest_files(path):
    """The newest file of every branch, leaving out branches whose newest file is more than MAX_FILE_AGE_DAYS
    older than the newest file of the whole chain (closed branches). Relative to the chain, not to today,
    so a day when the dataset itself is late does not drop the whole chain (the data check reports that)."""
    best = {}
    for r in rows(path):
        k = (r["chainid"], store_of(r))
        s = stamp(r["file_name"])
        if s >= best.get(k, ("", ""))[0]:
            best[k] = (s, r["file_name"])
    top = max((v[0][:8] for v in best.values() if v[0]), default="")
    oldest = ""
    if top:
        oldest = (dt.datetime.strptime(top, "%Y%m%d") - dt.timedelta(days=MAX_FILE_AGE_DAYS)).strftime("%Y%m%d")
    old = [k for k, v in best.items() if v[0] and v[0][:8] < oldest]
    if old:
        print(f"  ! {os.path.basename(path)}: {len(old)} branches with files older than {oldest} left out", file=sys.stderr)
    return {v[1] for k, v in best.items() if k not in set(old)}

def walk(o, out):
    if isinstance(o, dict):
        for k, v in o.items():
            k = k.lower()
            if isinstance(v, (dict, list)):
                walk(v, out)
            elif k == "itemcode":
                out.setdefault("codes", []).append(str(v))
            elif v not in (None, "", "NO_BODY"):
                out.setdefault(k, v)
    elif isinstance(o, list):
        for x in o: walk(x, out)

def fetch(name):
    import kagglehub
    return kagglehub.dataset_download(DATASET, path=name)

def load_chain(con, scraper, folder, suffix, day, max_promo_mb):
    stats = {}
    # stores
    try:
        p = fetch(f"{folder}/store_file_{suffix}.csv")
        last = {}
        n = 0
        for r in rows(p, FILE_COLS + ("chainname", "subchainname")):
            chain, sid = r.get("chainid"), (r.get("storeid") or "").lstrip("0") or "0"
            if not chain: continue
            con.execute("INSERT OR REPLACE INTO stores VALUES(?,?,?,?,?,?,?,?,?,?)", (chain, r.get("subchainid"), sid,
                r.get("chainname") or NAMES.get(scraper, ""), r.get("storename"), r.get("address"), r.get("city"), r.get("zipcode"), r.get("storetype"), day))
            n += 1
        stats["store"] = [1, n, 0]
        os.remove(p)
    except Exception as e:
        print(f"  ! stores {scraper}: {e}", file=sys.stderr); stats["store"] = [0, 0, 1]
    # prices (only the newest file of each branch)
    try:
        p = fetch(f"{folder}/price_full_file_{suffix}.csv")
        keep = newest_files(p)
        n = 0
        for r in rows(p):
            if r["file_name"] not in keep: continue
            code, price = r.get("itemcode"), collect.num(r.get("itemprice"))
            if not code or price is None: continue
            chain, sid = r["chainid"], store_of(r)
            name = r.get("itemname") or r.get("manufactureitemdescription") or ""
            con.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?,?,?,?,?)", (day, chain, sid, code, name, price,
                collect.num(r.get("unitofmeasureprice")), (r.get("priceupdatetime") or "").replace(".000", "") or None))
            con.execute("""INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(barcode) DO UPDATE SET
                last_seen=excluded.last_seen, name=COALESCE(NULLIF(products.name,''),excluded.name)""",
                (code, name, r.get("manufacturename"), collect.num(r.get("quantity")), r.get("unitqty"), r.get("unitofmeasure"),
                 1 if r.get("bisweighted") in ("1", "true") else 0, collect.num(r.get("qtyinpackage")), day, day))
            q = collect.num(r.get("quantity"))
            if q and (chain, code) not in collect.SEEN_SIZE:
                collect.SEEN_SIZE.add((chain, code))
                con.execute("INSERT OR IGNORE INTO sizes VALUES(?,?,?,?,?)", (code, chain, q, r.get("unitqty") or "", day))
            n += 1
        stats["price"] = [len(keep), n, 0]
        con.commit(); os.remove(p)
    except Exception as e:
        print(f"  ! prices {scraper}: {e}", file=sys.stderr); stats["price"] = [0, 0, 1]
    # promotions (skip files that would not fit on the runner's disk / time budget)
    try:
        import urllib.request
        name = f"{folder}/promo_full_file_{suffix}.csv"
        p = fetch(name)
        if os.path.getsize(p) > max_promo_mb * 2**20:
            print(f"  ! promos {scraper}: {os.path.getsize(p) >> 20} MB, skipped", file=sys.stderr)
            os.remove(p); stats["promo"] = [0, 0, 0]
        else:
            keep = newest_files(p)
            n = 0
            for r in rows(p):
                if r["file_name"] not in keep or not r.get("promotionid"): continue
                g = {}
                try: walk(json.loads(r.get("groups") or "{}"), g)
                except ValueError: pass
                con.execute(collect.PROMO_INSERT, (day, r["chainid"],
                    store_of(r), r["promotionid"], r.get("promotiondescription"),
                    (r.get("promotionstartdatetime") or "").replace("T", " ").replace(".000", ""),
                    (r.get("promotionenddatetime") or "").replace("T", " ").replace(".000", ""),
                    collect.num(g.get("minqty")), collect.num(g.get("maxqty")), collect.num(g.get("discountedprice")),
                    collect.num(g.get("discountrate")), collect.num(g.get("minpurchaseamount") or g.get("minpurchaseamnt")),
                    r.get("clubid") or g.get("clubid"), 1 if (r.get("additionaliscoupon") or "") in ("1", "true") else 0,
                    ",".join(g.get("codes", [])), r.get("rewardtype") or g.get("rewardtype") or None))
                n += 1
            stats["promo"] = [len(keep), n, 0]
            con.commit(); os.remove(p)
    except Exception as e:
        print(f"  ! promos {scraper}: {e}", file=sys.stderr); stats["promo"] = [0, 0, 1]
    return stats

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=dt.date.today().isoformat())
    ap.add_argument("--chains", nargs="*")
    ap.add_argument("--max-promo-mb", type=int, default=600)
    ap.add_argument("--db", default=collect.DB)
    a = ap.parse_args()
    con = sqlite3.connect(a.db)
    con.executescript(collect.SCHEMA)
    collect.migrate(con)
    now = dt.datetime.now().isoformat(timespec="seconds")
    for scraper in (a.chains or BLOCKED):
        folder, suffix = BLOCKED[scraper]
        print(f"== {scraper}", flush=True)
        st = load_chain(con, scraper, folder, suffix, a.date, a.max_promo_mb)
        for k, (f, r, e) in sorted(st.items()):
            con.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?)", (a.date, scraper + ":kaggle", k, f, r, e, now))
            print(f"{folder:32} {k:6} files={f:4} rows={r:8} errors={e}", flush=True)
        con.commit()
    con.close()

if __name__ == "__main__":
    main()
