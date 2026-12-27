"""
סל זול - אוסף מחירים
Downloads the price-transparency files (Stores, PriceFull, PromoFull) of every chain,
parses them, and keeps a price history by date and branch in a SQLite database.
Must run from an Israeli internet connection.

Usage:
  python collect.py                 # download today's files and load them
  python collect.py --load-only     # only parse files already in dumps/<date>
  python collect.py --chains SHUFERSAL RAMI_LEVY
"""
import argparse, datetime as dt, gzip, io, os, re, sqlite3, sys, zipfile, shutil
import xml.etree.ElementTree as ET

HERE = os.environ.get("SALZOL_DATA") or os.path.dirname(os.path.abspath(__file__))  # where salzol.db and dumps/ are
DB = os.path.join(HERE, "salzol.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS stores(chain_id TEXT, sub_chain_id TEXT, store_id TEXT, chain_name TEXT, store_name TEXT,
  address TEXT, city TEXT, zip TEXT, store_type TEXT, seen_date TEXT, PRIMARY KEY(chain_id, store_id));
CREATE TABLE IF NOT EXISTS products(barcode TEXT PRIMARY KEY, name TEXT, manufacturer TEXT, qty REAL, unit TEXT,
  unit_of_measure TEXT, weighted INTEGER, qty_in_package REAL, first_seen TEXT, last_seen TEXT);
CREATE TABLE IF NOT EXISTS prices(date TEXT, chain_id TEXT, store_id TEXT, barcode TEXT, item_name TEXT, price REAL,
  unit_price REAL, updated_at TEXT, PRIMARY KEY(date, chain_id, store_id, barcode));
CREATE TABLE IF NOT EXISTS promos(date TEXT, chain_id TEXT, store_id TEXT, promo_id TEXT, description TEXT,
  start TEXT, end TEXT, min_qty REAL, max_qty REAL, discounted_price REAL, discount_rate REAL, min_purchase REAL,
  club_id TEXT, coupon INTEGER, barcodes TEXT, reward_type TEXT, PRIMARY KEY(date, chain_id, store_id, promo_id));
CREATE TABLE IF NOT EXISTS sizes(barcode TEXT, chain_id TEXT, qty REAL, unit TEXT, first_seen TEXT,
  PRIMARY KEY(barcode, chain_id, qty, unit));
CREATE TABLE IF NOT EXISTS runs(date TEXT, chain TEXT, kind TEXT, files INTEGER, rows INTEGER, errors INTEGER, finished_at TEXT);
CREATE TABLE IF NOT EXISTS loaded_files(date TEXT, name TEXT, PRIMARY KEY(date, name));
CREATE INDEX IF NOT EXISTS ix_prices_barcode ON prices(barcode, date);
CREATE INDEX IF NOT EXISTS ix_prices_store ON prices(chain_id, store_id, date);
"""

PROMO_COLS = ("date, chain_id, store_id, promo_id, description, start, end, min_qty, max_qty, discounted_price, "
              "discount_rate, min_purchase, club_id, coupon, barcodes, reward_type")
PROMO_INSERT = f"INSERT OR REPLACE INTO promos({PROMO_COLS}) VALUES({','.join('?' * 16)})"

def migrate(con):
    """Add the columns that newer versions keep to a database made by an older version (history is kept for months)."""
    have = {r[1] for r in con.execute("PRAGMA table_info(promos)")}
    if "reward_type" not in have:  # RewardType of the promotion (1 = discounted price, 2 = discount rate, ...)
        con.execute("ALTER TABLE promos ADD COLUMN reward_type TEXT")
    con.commit()

def low(tag):
    return tag.rsplit("}", 1)[-1].lower()

def read_bytes(path):
    """Files can arrive as xml, gz or zip; return the XML bytes."""
    with open(path, "rb") as f:
        b = f.read()
    if b[:2] == b"\x1f\x8b":
        b = gzip.decompress(b)
    elif b[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(b)) as z:
            b = z.read(z.namelist()[0])
    return b

def records(path, item_tags):
    """Yield (header, record) dicts for every element whose tag is in item_tags.
    Tag names differ in case between chains, so everything is lowercased."""
    b = read_bytes(path)
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        b = b.decode("utf-16").encode("utf-8")
        b = re.sub(rb'encoding="[^"]+"', b'encoding="utf-8"', b, count=1)
    header = {}
    depth_item = None
    for ev, el in ET.iterparse(io.BytesIO(b), events=("start", "end")):
        t = low(el.tag)
        if ev == "start":
            if t in item_tags and depth_item is None:
                depth_item = el
            continue
        if depth_item is None:
            if len(el) == 0 and el.text and el.text.strip():
                header[t] = el.text.strip()
            continue
        if el is depth_item:
            rec = {}
            for c in el.iter():
                if c is el:
                    continue
                ct = low(c.tag)
                if len(c) == 0:
                    v = (c.text or "").strip()
                    if ct in rec and ct in ("itemcode",):
                        rec.setdefault("_codes", [rec[ct]]).append(v)
                    rec[ct] = v
            yield header, rec
            depth_item = None
            el.clear()

def num(v):
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None

def kind_of(name):
    n = name.lower()
    if "pricefull" in n: return "price"
    if "promofull" in n: return "promo"
    if "store" in n: return "store"
    return None

CHAIN_NAMES = {}

def load_stores(con, path, day):
    n = 0
    for h, r in records(path, {"store", "branch"}):
        chain = r.get("chainid") or h.get("chainid") or ""
        sid = (r.get("storeid") or r.get("storeid") or "").lstrip("0") or "0"
        cname = r.get("chainname") or h.get("chainname") or ""
        if cname: CHAIN_NAMES[chain] = cname
        con.execute("INSERT OR REPLACE INTO stores VALUES(?,?,?,?,?,?,?,?,?,?)", (chain, r.get("subchainid") or h.get("subchainid"),
            sid, cname, r.get("storename"), r.get("address"), r.get("city"), r.get("zipcode"), r.get("storetype"), day))
        n += 1
    return n

def upd_of(r):
    """Price update time: the field name differs between chains."""
    v = r.get("priceupdatedate") or r.get("priceupdatetime") or r.get("updatedate") or r.get("lastupdatedate")
    if not v:
        for k, x in r.items():
            if "update" in k and x:
                v = x; break
    if v and r.get("lastupdatetime") and len(str(v)) <= 10:
        v = f"{v} {r.get('lastupdatetime')}"
    return v or None

SEEN_SIZE = set()  # one size row per chain+barcode per run (package size history, for shrinkflation)

def store_from_name(name):
    """Store id from a transparency file name, e.g. PriceFull7290055700007-001-400-20261210-060000.gz -> "400".
    Same rule as israeli_prices.chains.base.parse_filename: the last segment before the date when at least
    two segments precede it, or the only one for per-store files. None when the name has another layout."""
    m = re.match(r"^(?:Price|Promo)(?:Full)?\d{13}-(.+?)(?:\.(?:gz|xml|zip))?$", os.path.basename(name or ""), re.I)
    if not m:
        return None
    seg = m.group(1).split("-")
    i = next((j for j, x in enumerate(seg) if len(x) in (8, 12) and x.isdigit()), None)
    if i is None or i == 0 or not seg[i - 1].isdigit():
        return None
    return seg[i - 1].lstrip("0") or "0"

def load_prices(con, path, day):
    n = 0
    # Carrefour's converted branches (400-473) keep their old StoreId inside the file; the file name carries the
    # id that the Stores file uses (rxradar/israeli-prices docs/chains.md). Without this ~55 Carrefour branches
    # had prices under ids that no Stores row knows, and the site dropped them.
    fname_sid = store_from_name(path)
    for h, r in records(path, {"item", "product"}):
        code = r.get("itemcode")
        price = num(r.get("itemprice"))
        if not code or price is None:
            continue
        chain = h.get("chainid") or r.get("chainid") or ""
        xml_sid = (h.get("storeid") or r.get("storeid") or "").lstrip("0") or "0"
        sid = fname_sid or xml_sid
        if n == 0 and fname_sid and fname_sid != xml_sid:
            print(f"  ~ {os.path.basename(path)}: store {xml_sid} inside the file, {fname_sid} in its name (using the name)", file=sys.stderr)
        name = r.get("itemname") or r.get("manufactureritemdescription") or ""
        con.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?,?,?,?,?)", (day, chain, sid, code, name, price,
            num(r.get("unitofmeasureprice")), upd_of(r)))
        con.execute("""INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(barcode) DO UPDATE SET
            last_seen=excluded.last_seen, name=COALESCE(NULLIF(products.name,''),excluded.name)""",
            (code, name, r.get("manufacturername"), num(r.get("quantity")), r.get("unitqty"), r.get("unitofmeasure"),
             1 if r.get("bisweighted") in ("1", "true") else 0, num(r.get("qtyinpackage")), day, day))
        q = num(r.get("quantity"))
        if q and (chain, code) not in SEEN_SIZE:
            SEEN_SIZE.add((chain, code))
            con.execute("INSERT OR IGNORE INTO sizes VALUES(?,?,?,?,?)", (code, chain, q, (r.get("unitqty") or "").strip(), day))
        n += 1
    return n

def when(r, k):
    """Promotion start/end: PromotionEndDate + PromotionEndHour, or one PromotionEndDateTime field (both dialects
    exist, see israeli_prices.core.parse); "" when the file has neither."""
    d, h = r.get(f"promotion{k}date"), r.get(f"promotion{k}hour")
    if not d and r.get(f"promotion{k}datetime"):
        return r[f"promotion{k}datetime"].replace("T", " ").replace(".000", "")
    return (d or "") + " " + (h or "")

def load_promos(con, path, day):
    n = 0
    for h, r in records(path, {"promotion", "sale"}):
        pid = r.get("promotionid")
        if not pid:
            continue
        chain = h.get("chainid") or ""
        sid = (h.get("storeid") or "").lstrip("0") or "0"
        codes = r.get("_codes") or ([r["itemcode"]] if r.get("itemcode") else [])
        con.execute(PROMO_INSERT, (day, chain, sid, pid,
            r.get("promotiondescription"), when(r, "start"), when(r, "end"), num(r.get("minqty")), num(r.get("maxqty")),
            num(r.get("discountedprice")), num(r.get("discountrate")), num(r.get("minpurchaseamnt") or r.get("minpurchaseamount")),
            r.get("clubid"), 1 if r.get("iscoupon") in ("1", "true") else 0, ",".join(codes), r.get("rewardtype") or None))
        n += 1
    return n

# Download layer: israeli-prices (MIT, https://github.com/rxradar/israeli-prices).
# Folder names keep the old il-supermarket-scraper names so the nightly log and the data check read the same.
# "meshnat-yosef" is the Bina portal ktshivuk (old MESHMAT_YOSEF_2) and "city-market" is the Bina portal
# citymarketkiryatgat (old CITY_MARKET_KIRYATGAT); CITY_MARKET_SHOPS/MESHMAT_YOSEF_1 were other portals.
SLUG_DIR = {
    "shufersal": "SHUFERSAL", "super-pharm": "SUPER_PHARM", "wolt": "WOLT", "carrefour": "YAYNO_BITAN_AND_CARREFOUR",
    "hatzi-hinam": "HAZI_HINAM", "rami-levy": "RAMI_LEVY", "tiv-taam": "TIV_TAAM", "yochananof": "YOHANANOF",
    "osher-ad": "OSHER_AD", "dor-alon": "DOR_ALON", "keshet-teamim": "KESHET", "super-cofix": "SUPER_COFIX",
    "politzer": "POLIZER", "stop-market": "STOP_MARKET", "fresh-market": "FRESH_MARKET_AND_SUPER_DOSH",
    "salach-dabach": "SALACH_DABACH", "super-yuda": "SUPER_YUDA", "yellow": "YELLOW", "good-pharm": "GOOD_PHARM",
    "super-bareket": "BAREKET", "king-store": "KING_STORE", "maayan-2000": "MAAYAN_2000",
    "meshnat-yosef": "MESHMAT_YOSEF_2", "shefa-birkat-hashem": "SHEFA_BARCART_ASHEM", "shuk-hayir": "SHUK_AHIR",
    "super-sapir": "SUPER_SAPIR", "zol-vebegadol": "ZOL_VEBEGADOL", "city-market": "CITY_MARKET_KIRYATGAT",
    "victory": "VICTORY_NEW_SOURCE", "mahsanei-hashuk": "MAHSANI_ASHUK_NEW_SOURCE", "het-cohen": "HET_COHEN_NEW_SOURCE",
    "nativ-hahesed": "NETIV_HASED",  # not in israeli-prices 0.3.1: netiv.py, used only with IL_PROXY (else Kaggle)
}
DIR_SLUG = {v: k for k, v in SLUG_DIR.items()}
# Portals that answer only Israeli addresses: without IL_PROXY they come from the Kaggle dataset (kaggle_import.py)
BLOCKED_ABROAD = ["YAYNO_BITAN_AND_CARREFOUR", "SUPER_PHARM", "HAZI_HINAM", "VICTORY_NEW_SOURCE",
                  "MAHSANI_ASHUK_NEW_SOURCE", "HET_COHEN_NEW_SOURCE", "NETIV_HASED"]
# The whole collection runs on a server in Israel (server/daily.sh): every portal is reached directly
IN_ISRAEL = os.environ.get("SALZOL_IN_ISRAEL") == "1"
PER_CHAIN_SECONDS = 20 * 60
DOWNLOAD_THREADS = 4
# Portals keep listing the last PriceFull of branches that closed months ago (Shufersal, Yellow, Super Yuda,
# Yochananof): such a file is not today's price. Files older than this are left out.
MAX_FILE_AGE_DAYS = 3
FILE_CHAIN_RE = re.compile(r"^[A-Za-z]+(\d{13})-")

def all_chains():
    import israeli_prices as ilp
    slugs = [c.slug for c in ilp.list_chains() if c.implemented]
    # Netiv Hased has its own small adapter (netiv.py); its portal answers only Israeli addresses
    if (os.environ.get("IL_PROXY") or IN_ISRAEL) and "nativ-hahesed" not in slugs:
        slugs.append("nativ-hahesed")
    return slugs

def slug_of(name):
    n = name.strip()
    return DIR_SLUG.get(n.upper(), n.lower().replace("_", "-"))

def new_client(slug=None):
    """Through the Israeli server (IL_PROXY) only for the chains that block addresses abroad: if the server is down,
    every other chain is still collected directly."""
    if os.environ.get("IL_PROXY") and (slug is None or SLUG_DIR.get(slug) in BLOCKED_ABROAD):
        from israeli_prices.core.http import HttpClient
        return HttpClient(proxy=os.environ["IL_PROXY"])
    return None

def download(dump_dir, chains):
    """Newest Stores file, and the newest PriceFull and PromoFull of every store, into dump_dir."""
    import time
    from israeli_prices import FileType as T
    from netiv import adapter
    t0 = time.time()
    for slug in chains:
        ad = adapter(slug, client=new_client(slug))
        for ft in (T.STORES, T.PRICE_FULL, T.PROMO_FULL):
            if time.time() - t0 > PER_CHAIN_SECONDS:
                print(f"  ! {slug}: time limit, skipped {ft.value}", file=sys.stderr); break
            best = {}
            old = 0
            too_old = dt.datetime.now() - dt.timedelta(days=MAX_FILE_AGE_DAYS)
            try:
                for r in ad.iter_files(file_type=ft):  # newest first
                    if time.time() - t0 > PER_CHAIN_SECONDS:
                        break
                    if ft != T.STORES and r.published_at and r.published_at.replace(tzinfo=None) < too_old:
                        old += 1
                        continue
                    if ft == T.STORES:
                        # one portal can serve several chain ids (City Market: 7290058266241 and 7290058288090),
                        # each with its own Stores file: keep the newest Stores file of every chain id
                        m = FILE_CHAIN_RE.match(r.name)
                        k = m.group(1) if m else ""
                    else:
                        k = r.store_id or ""
                    if k not in best:
                        best[k] = r
            except Exception as e:
                print(f"  ! list {slug} {ft.value}: {e}", file=sys.stderr)
            if old:
                print(f"  ! {slug} {ft.value}: {old} files older than {MAX_FILE_AGE_DAYS} days left out", file=sys.stderr)
            todo = list(best.values())
            if len(todo) <= 1:
                fetch_all(slug, None, ad, todo, dump_dir, t0)
            else:
                fetch_all(slug, None, None, todo, dump_dir, t0)

def fetch_all(slug, client, ad, refs, dump_dir, t0):
    """Download refs, reusing one logged-in adapter per worker thread (a fresh adapter per file logs in every time)."""
    import time, threading
    from concurrent.futures import ThreadPoolExecutor
    from netiv import adapter
    local = threading.local()

    def one(r):
        if time.time() - t0 > PER_CHAIN_SECONDS:
            return
        a = ad
        if a is None:
            if not hasattr(local, "ad"):
                local.ad = adapter(slug, client=new_client(slug))  # own session per thread
            a = local.ad
        name = r.name if re.search(r"\.(gz|xml|zip)$", r.name, re.I) else r.name + ".gz"
        try:
            data = a.download(r)
            with open(os.path.join(dump_dir, name), "wb") as f:
                f.write(data)
        except Exception as e:
            print(f"  ! {r.name}: {e}", file=sys.stderr)

    if ad is not None:
        for r in refs:
            one(r)
        return
    with ThreadPoolExecutor(DOWNLOAD_THREADS) as ex:
        list(ex.map(one, refs))

def load_dir(con, dump_dir, day):
    order = {"store": 0, "price": 1, "promo": 2}
    files = []
    newest = {}  # only the newest file per chain/store/kind (the dump also holds older days)
    for root, _, names in os.walk(dump_dir):
        if "status" in root.split(os.sep):
            continue
        for nm in names:
            k = kind_of(nm)
            m = re.match(r"^(.*)-(\d{8})-?(\d{1,6})?$", re.sub(r"\.(gz|xml)$", "", nm, flags=re.I)) if k else None
            if m:
                key = (root, k, m.group(1)); stamp = m.group(2) + (m.group(3) or "")
                if key not in newest or stamp > newest[key][0]:
                    newest[key] = (stamp, nm)
    keep = {(r, v[1]) for (r, _, _), v in newest.items()}
    for root, _, names in os.walk(dump_dir):
        if "status" in root.split(os.sep):
            continue
        for nm in names:
            k = kind_of(nm)
            if k and (not newest or (root, nm) in keep):
                files.append((order[k], k, os.path.join(root, nm)))
    stats = {}
    for _, k, p in sorted(files):
        chain = os.path.basename(os.path.dirname(p))
        s = stats.setdefault((chain, k), [0, 0, 0])
        try:
            s[1] += {"store": load_stores, "price": load_prices, "promo": load_promos}[k](con, p, day)
            s[0] += 1
            # hourly.py does not load a full file again that the morning collection already loaded
            con.execute("INSERT OR IGNORE INTO loaded_files VALUES(?,?)", (day, os.path.basename(p)))
        except Exception as e:  # one broken file must not stop the rest
            s[2] += 1
            print(f"  ! {os.path.basename(p)}: {e}", file=sys.stderr)
        con.commit()
    now = dt.datetime.now().isoformat(timespec="seconds")
    for (chain, k), (f, r, e) in sorted(stats.items()):
        con.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?)", (day, chain, k, f, r, e, now))
        print(f"{chain:32} {k:6} files={f:4} rows={r:8} errors={e}")
    con.commit()
    return stats

def collect_chain(con, slug, dump_dir, day):
    """Download and load one chain, then delete its files so the disk never fills up. Returns its price file count."""
    ch = SLUG_DIR.get(slug, slug.upper().replace("-", "_"))
    cdir = os.path.join(dump_dir, ch)
    os.makedirs(cdir, exist_ok=True)
    print(f"== {ch}", flush=True)
    stats = {}
    try:
        download(cdir, [slug])
    except Exception as e:
        print(f"  ! download {ch}: {e}", file=sys.stderr)
    try:
        stats = load_dir(con, cdir, day) or {}
    except Exception as e:
        print(f"  ! load {ch}: {e}", file=sys.stderr)
    shutil.rmtree(cdir, ignore_errors=True)
    return sum(v[0] for (_, k), v in stats.items() if k == "price")

def last_price_files(con, chain, day):
    """Price files of the chain's most recent earlier day (0 when there is none)."""
    r = con.execute("SELECT MAX(files) FROM runs WHERE chain=? AND kind='price' AND date=("
                    "SELECT MAX(date) FROM runs WHERE chain=? AND kind='price' AND date<?)", (chain, chain, day)).fetchone()
    return r[0] or 0

def partial(now, prev):
    """Fewer than half of the price files of last time (and last time had a few)."""
    return prev >= 4 and now * 2 < prev

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=dt.date.today().isoformat())
    ap.add_argument("--load-only", action="store_true")
    ap.add_argument("--chains", nargs="*")
    ap.add_argument("--skip", nargs="*", default=[], help="chains to leave out (e.g. the ones kaggle_import.py brings)")
    a = ap.parse_args()
    dump_dir = os.path.join(HERE, "dumps", a.date)
    os.makedirs(dump_dir, exist_ok=True)
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    migrate(con)
    if a.load_only:
        load_dir(con, dump_dir, a.date)
    else:
        # one chain at a time: download, load, delete, so the disk never fills up
        skip = {slug_of(c) for c in a.skip}
        slugs = [s for s in ([slug_of(c) for c in a.chains] if a.chains else all_chains()) if s not in skip]
        got = {slug: collect_chain(con, slug, dump_dir, a.date) for slug in slugs}
        # A chain that published only part of its files when we reached it (Osher Ad puts its full price files
        # online around 07:50 Israel time; 14.12 and 16.12 a run at 07:37 found 2 of 24): try it again at the end
        # of the run, an hour or more later. Rows are INSERT OR REPLACE, so a second pass only adds the missing stores.
        for slug in slugs:
            prev = last_price_files(con, SLUG_DIR.get(slug, slug.upper().replace("-", "_")), a.date)
            if partial(got[slug], prev):
                print(f"  ~ {slug}: {got[slug]} price files today, {prev} last time: trying again", flush=True)
                got[slug] = max(got[slug], collect_chain(con, slug, dump_dir, a.date))
                if partial(got[slug], prev):
                    print(f"  ! {slug}: still {got[slug]} of {prev} price files after a second try", file=sys.stderr)
    con.close()
    print("Done:", DB)

if __name__ == "__main__":
    main()
