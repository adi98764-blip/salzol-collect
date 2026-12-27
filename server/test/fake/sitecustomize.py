"""Test only: fake chain portals, so the whole daily run can be tested without reaching any chain.

Put this folder in PYTHONPATH and set FAKE_DB to a salzol.db with one collected day. Every portal then "publishes"
that day's prices again as files dated today (one price in 50 is 0.10 higher). Any real network request fails.
FAKE_CHAINS="rami-levy nativ-hahesed" limits which chains publish; the others return an empty list.
FAKE_BROKEN="wolt" makes a chain's portal answer with an error.
"""
import os
if os.environ.get("FAKE_DB"):
    import datetime as dt, gzip, sqlite3, threading, zlib
    from xml.sax.saxutils import escape
    import httpx
    import israeli_prices as ilp
    from israeli_prices import FileType as T
    from israeli_prices.core import http as ilp_http

    def no_network(self, method, url, **k):
        raise AssertionError(f"TEST: a real request was tried: {method} {url}")
    httpx.Client.request = no_network

    NOW = dt.datetime.now().replace(hour=6, minute=0, second=0, microsecond=0)
    CHAINS = {c.slug: c.chain_id for c in ilp.list_chains() if c.implemented}
    CHAINS["nativ-hahesed"] = "7290058160839"
    only, broken = os.environ.get("FAKE_CHAINS", "").split(), os.environ.get("FAKE_BROKEN", "").split()
    local = threading.local()

    def db():
        if not hasattr(local, "con"):
            local.con = sqlite3.connect(f"file:{os.environ['FAKE_DB']}?mode=ro", uri=True)
        return local.con

    IDS = [r[0] for r in db().execute("SELECT DISTINCT chain_id FROM prices UNION SELECT DISTINCT chain_id FROM stores")]
    BRANCHES = {i: [r[0] for r in db().execute("SELECT DISTINCT store_id FROM prices WHERE date=(SELECT MAX(date) FROM prices) AND chain_id=?", (i,))] for i in IDS}
    DAY = db().execute("SELECT MAX(date) FROM prices").fetchone()[0]
    TAKEN = set(CHAINS.values())

    def ids(slug):   # City Market's portal also serves the chain ids no other portal has
        return [CHAINS[slug]] + ([i for i in IDS if i not in TAKEN] if slug == "city-market" else [])

    def tag(k, v):
        return f"<{k}>{escape(str(v))}</{k}>" if v is not None else f"<{k}></{k}>"

    def content(name):
        kind, rest = next((k, name[len(k):]) for k in ("PriceFull", "PromoFull", "Stores") if name.startswith(k))
        chain, x = rest[:13], [f"<root>{tag('ChainId', rest[:13])}"]
        if kind == "Stores":
            for sid, cn, sn, ad, ci, z, st in db().execute("SELECT store_id, chain_name, store_name, address, city, zip, store_type FROM stores WHERE chain_id=?", (chain,)):
                x.append("<Store>" + tag("StoreId", sid) + tag("ChainName", cn) + tag("StoreName", sn) + tag("Address", ad) + tag("City", ci) + tag("ZipCode", z) + tag("StoreType", st) + "</Store>")
        else:
            sid = rest.split("-")[2].lstrip("0") or "0"
            x.append(tag("StoreId", sid))
            if kind == "PriceFull":
                for code, nm, p, up, upd, man, q, u, uom, w, qp in db().execute("""SELECT x.barcode, x.item_name, x.price, x.unit_price, x.updated_at,
                        p.manufacturer, p.qty, p.unit, p.unit_of_measure, p.weighted, p.qty_in_package FROM prices x LEFT JOIN products p ON p.barcode=x.barcode
                        WHERE x.date=? AND x.chain_id=? AND x.store_id=?""", (DAY, chain, sid)):
                    if zlib.crc32(code.encode()) % 50 == 0 and p > 1:
                        p, upd = round(p + .1, 2), NOW.strftime("%Y-%m-%d %H:%M:%S")
                    x.append("<Item>" + tag("PriceUpdateDate", upd) + tag("ItemCode", code) + tag("ItemName", nm) + tag("ManufacturerName", man) + tag("UnitQty", u) + tag("Quantity", q)
                             + tag("UnitOfMeasure", uom) + tag("bIsWeighted", w) + tag("QtyInPackage", qp) + tag("ItemPrice", p) + tag("UnitOfMeasurePrice", up) + "</Item>")
            else:
                rows = db().execute("""SELECT promo_id, description, start, end, min_qty, max_qty, discounted_price, discount_rate,
                        min_purchase, club_id, coupon, barcodes, reward_type FROM promos WHERE date=? AND chain_id=? AND store_id=?""", (DAY, chain, sid)).fetchall()
                if chain == CHAINS["super-pharm"] and not rows:   # its promotions were never collected (too large): make up as many as a big chain has
                    codes = [r[0] for r in db().execute("SELECT barcode FROM prices WHERE date=? AND chain_id=? AND store_id=? LIMIT 6000", (DAY, chain, sid))]
                    rows = [(f"t{i}", "מבצע בדיקה", "2026-01-01 00:00", "2027-12-31 23:59", 1, 0, 0.5, None, None, "0", 0, ",".join(codes[i * 3:i * 3 + 12]), "1") for i in range(2000)]
                for pid, d, s, e, mn, mx, dp, dr, mp, club, cou, codes, rt in rows:
                    x.append("<Promotion>" + tag("PromotionId", pid) + tag("PromotionDescription", d) + tag("PromotionStartDateTime", (s or "").strip()) + tag("PromotionEndDateTime", (e or "").strip())
                             + tag("MinQty", mn) + tag("MaxQty", mx) + tag("DiscountedPrice", dp) + tag("DiscountRate", dr) + tag("MinPurchaseAmnt", mp) + tag("ClubId", club) + tag("IsCoupon", cou)
                             + tag("RewardType", rt) + "<Items>" + "".join(f"<Item><ItemCode>{escape(c)}</ItemCode></Item>" for c in (codes or "").split(",") if c) + "</Items></Promotion>")
        return gzip.compress("".join(x + ["</root>"]).encode(), 1)

    def names(slug, kind):
        if slug in broken:
            raise RuntimeError("TEST: portal down")
        if only and slug not in only:
            return []
        stamp = NOW.strftime("%Y%m%d-%H%M%S")
        if kind == "Stores":
            return [f"Stores{i}-000-{stamp}.gz" for i in ids(slug)]
        return [f"{kind}{i}-001-{int(s):03d}-{stamp}.gz" for i in ids(slug) for s in BRANCHES.get(i, [])]

    class Fake:
        def __init__(self, slug): self.slug = slug
        def iter_files(self, file_type=None, store_id=None):
            from israeli_prices.chains.base import parse_filename
            for n in names(self.slug, file_type.value):
                _, sid, when = parse_filename(n)
                yield ilp.FileRef(chain=self.slug, name=n, file_type=file_type, url="fake:" + n, store_id=sid, published_at=when)
        def download(self, ref): return content(ref.name)
    ilp.get_adapter = lambda slug, client=None: Fake(slug)

    class Answer:
        def __init__(self, b): self.content = b
        @property
        def text(self): return self.content.decode()
    def get(self, url, params=None):   # netiv.py reads its portal's page itself: give it one
        base = "http://141.226.203.152/"
        assert url.startswith(base), f"TEST: a real request was tried: {url}"
        if url == base:
            return Answer("".join(f'<tr><td><a href="files/{n}">{n}</a></td></tr>' for k in ("Stores", "PriceFull", "PromoFull") for n in names("nativ-hahesed", k)).encode())
        return Answer(content(url.rsplit("/", 1)[1]))
    ilp_http.HttpClient.get = get
