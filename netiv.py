"""
סל זול - Netiv Hased (נתיב החסד), the one chain that israeli-prices 0.3.1 does not implement.

Its portal (http://141.226.203.152/) is a plain web page with a table: one row per file, a link to the file in
each row. It answers only Israeli IP addresses, so it is reached through IL_PROXY like the other blocked chains.
Until the Israeli server existed, this chain came from the Kaggle dataset (kaggle_import.py).

This module offers the two calls collect.py and hourly.py use on an israeli-prices adapter: iter_files() (newest
first) and download(). Written from the file-name rules of the price-transparency regulations; it was not run
against the live portal yet (it is blocked outside Israel): the first run on the Israeli server is its test.
"""
import datetime as dt, re, urllib.parse
from dataclasses import dataclass

URL = "http://141.226.203.152/"
CHAIN_ID = "7290058160839"
# PriceFull7290058160839-001-005-20261216-0600.gz / Price7290058160839-005-202612161200.gz / Stores7290058160839-...
NAME_RE = re.compile(r"^(PriceFull|PromoFull|Price|Promo|Stores)(\d{13})-(.+?)(?:\.(gz|xml|zip))?$", re.I)
KINDS = {"pricefull": "PriceFull", "promofull": "PromoFull", "price": "Price", "promo": "Promo", "stores": "Stores"}

@dataclass
class Ref:
    name: str
    url: str
    file_type: object
    store_id: str | None
    published_at: dt.datetime | None

def parse_name(name):
    """(kind, store_id, published_at) of a file name, or None when it is not a transparency file."""
    m = NAME_RE.match(name)
    if not m:
        return None
    kind = KINDS[m.group(1).lower()]
    seg = m.group(3).split("-")
    i = next((j for j, x in enumerate(seg) if len(x) >= 8 and x[:8].isdigit() and x[:2] == "20"), None)
    when = None
    if i is not None:
        digits = re.sub(r"\D", "", "".join(seg[i:]))
        for n, fmt in ((14, "%Y%m%d%H%M%S"), (12, "%Y%m%d%H%M"), (8, "%Y%m%d")):
            if len(digits) >= n:
                try:
                    when = dt.datetime.strptime(digits[:n], fmt); break
                except ValueError:
                    continue
    store = None
    if kind != "Stores" and i:
        store = seg[i - 1].lstrip("0") or "0"
    return kind, store, when

class NetivAdapter:
    def __init__(self, client=None):
        if client is None:
            from israeli_prices.core.http import HttpClient
            client = HttpClient()
        self.client = client

    def iter_files(self, file_type=None, store_id=None):
        html = self.client.get(URL).text
        refs, found = [], 0
        for href in re.findall(r'href\s*=\s*["\']([^"\']+)["\']', html, re.I):
            u = urllib.parse.urlparse(href)
            # the file name is the last part of the path, or a query value (Download.aspx?file=PriceFull...)
            cands = [u.path.rstrip("/").split("/")[-1]] + [v for vs in urllib.parse.parse_qs(u.query).values() for v in vs]
            name, p = next(((n, parse_name(n)) for n in map(urllib.parse.unquote, cands) if parse_name(n)), (None, None))
            if not p:
                continue
            found += 1
            kind, store, when = p
            if file_type is not None and getattr(file_type, "value", file_type) != kind:
                continue
            if store_id is not None and store != str(store_id).lstrip("0"):
                continue
            refs.append(Ref(name, urllib.parse.urljoin(URL, href), file_type, store, when))
        if not found:
            import sys
            print(f"  ! Netiv Hased: no transparency files found on {URL} (page layout changed?)", file=sys.stderr)
        refs.sort(key=lambda r: r.published_at or dt.datetime.min, reverse=True)
        return iter(refs)

    def download(self, ref):
        return self.client.get(ref.url).content

def adapter(slug, client=None):
    """israeli-prices adapter for a chain, or ours for Netiv Hased."""
    if slug == "nativ-hahesed":
        return NetivAdapter(client)
    import israeli_prices as ilp
    return ilp.get_adapter(slug, client=client)
