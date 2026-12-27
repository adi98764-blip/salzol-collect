"""
סל זול - hourly price updates (runs every hour once the Israeli server exists).

The morning collection (collect.py) loads every branch's full price file once a day. During the day the chains
publish update files (Price..., Promo...) with only the items that changed, and some branches publish a new full
file. This script adds those to the newest day in salzol.db, so the site can show prices from the last hour.

It keeps no state of its own: every run starts from the database the morning collection saved, and applies all
of today's update files again, oldest first. The files are kept in dumps-hourly/<date>/ between runs (the
workflow saves that folder with actions/cache), so each run downloads only the files published since the last.

A price row is replaced only by a newer price update time, so the order of the files does not matter.
Full files the morning collection already loaded (table loaded_files) are not loaded again.

Usage: python hourly.py [--chains SHUFERSAL ...] [--minutes 45]
Needs an Israeli address for 7 chains: IL_PROXY (http://user:password@server:port), as collect.py.
"""
import argparse, datetime as dt, os, re, sqlite3, sys, time
from zoneinfo import ZoneInfo
import collect
from collect import records, num, upd_of, store_from_name, load_promos

IL = ZoneInfo("Asia/Jerusalem")
PER_CHAIN_SECONDS = 6 * 60

def stamp(v):
    """A price update time as 14 digits (YYYYMMDDHHMMSS) for comparing; the chains write it in several formats,
    some day first ("12/12/2026 10:00", see export.upd_day)."""
    v = str(v or "").strip()
    m = re.match(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(.*)$", v)
    if m:
        v = f"{m.group(3)}{int(m.group(2)):02d}{int(m.group(1)):02d}{m.group(4)}"
    d = re.sub(r"\D", "", v)
    return (d + "0" * 14)[:14] if len(d) >= 8 else ""

CHAIN_RE = re.compile(r"^(?:Price|Promo)(?:Full)?(\d{13})-", re.I)

def file_key(name):
    """(price or promo, chain id, store id) of a price/promotion file name, or None."""
    m = CHAIN_RE.match(name)
    sid = store_from_name(name)
    if not m or sid is None:
        return None
    return ("promo" if name.lower().startswith("promo") else "price", m.group(1), sid)

def morning_times(loaded):
    """The time of the full file this morning's collection loaded, per (kind, chain, store). A file of the same
    store that is not newer (an earlier full file, an update the full file already includes) is not loaded."""
    out = {}
    for n in loaded or ():
        k = file_key(n)
        if k:
            out[k] = max(out.get(k, ""), file_time(n))
    return out

def is_old(name, morning):
    k = file_key(name)
    return k is not None and k in morning and file_time(name) <= morning[k]

def load_updates(con, path, day):
    """Price rows of an update (or full) file, each only where it is newer than the row we have."""
    n = 0
    fname_sid = store_from_name(path)
    for h, r in records(path, {"item", "product"}):
        code = r.get("itemcode")
        price = num(r.get("itemprice"))
        if not code or price is None:
            continue
        chain = h.get("chainid") or r.get("chainid") or ""
        sid = fname_sid or (h.get("storeid") or r.get("storeid") or "").lstrip("0") or "0"
        upd = upd_of(r)
        old = con.execute("SELECT updated_at FROM prices WHERE date=? AND chain_id=? AND store_id=? AND barcode=?",
                          (day, chain, sid, code)).fetchone()
        if old and stamp(old[0]) > stamp(upd):
            continue
        name = r.get("itemname") or r.get("manufactureritemdescription") or ""
        con.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?,?,?,?,?)",
                    (day, chain, sid, code, name, price, num(r.get("unitofmeasureprice")), upd))
        con.execute("INSERT OR IGNORE INTO products(barcode, name, manufacturer, qty, unit, unit_of_measure, weighted, "
                    "qty_in_package, first_seen, last_seen) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (code, name, r.get("manufacturername"), num(r.get("quantity")), r.get("unitqty"),
                     r.get("unitofmeasure"), 1 if r.get("bisweighted") in ("1", "true") else 0,
                     num(r.get("qtyinpackage")), day, day))
        n += 1
    return n

def fetch_today(slug, client, cdir, today, loaded, morning, deadline):
    """Download today's update and full files of one chain that are not in cdir yet. Returns how many."""
    from israeli_prices import FileType as T
    from netiv import adapter
    ad = adapter(slug, client=client)
    got = 0
    for ft in (T.PRICE, T.PROMO, T.PRICE_FULL, T.PROMO_FULL):
        try:
            for r in ad.iter_files(file_type=ft):  # newest first
                if time.time() > deadline:
                    print(f"  ! {slug}: time limit at {ft.value}", file=sys.stderr); return got
                if r.published_at is None:
                    continue
                if r.published_at.date() < today:
                    break
                name = r.name if re.search(r"\.(gz|xml|zip)$", r.name, re.I) else r.name + ".gz"
                if ft in (T.PRICE_FULL, T.PROMO_FULL) and (loaded is None or name in loaded):
                    continue  # this morning's full file is already in the database
                if is_old(name, morning):
                    continue  # not newer than the full file this morning's collection loaded for this store
                path = os.path.join(cdir, name)
                if os.path.exists(path):
                    continue
                try:
                    data = ad.download(r)
                    with open(path + ".part", "wb") as f:
                        f.write(data)
                    os.replace(path + ".part", path)  # a run stopped mid-file leaves no broken file
                    got += 1
                except Exception as e:
                    print(f"  ! {r.name}: {e}", file=sys.stderr)
        except Exception as e:
            print(f"  ! list {slug} {ft.value}: {e}", file=sys.stderr)
    return got

def file_time(name):
    m = re.search(r"-(20\d{6})-?(\d{4,6})?", name)
    return (m.group(1) + (m.group(2) or "")).ljust(14, "0") if m else ""

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chains", nargs="*")
    ap.add_argument("--minutes", type=int, default=45, help="stop downloading after this many minutes")
    ap.add_argument("--any-day", action="store_true", help="run even when this morning's collection is missing")
    a = ap.parse_args()
    now = dt.datetime.now(IL)
    today = now.date()
    con = sqlite3.connect(collect.DB)
    con.executescript(collect.SCHEMA)
    collect.migrate(con)
    day = con.execute("SELECT MAX(date) FROM prices").fetchone()[0]
    if not day:
        print("no prices in salzol.db: the morning collection has to run first"); return
    if day != today.isoformat() and not a.any_day:
        print(f"newest collection is {day}, not today ({today}): the morning collection has not run yet, nothing to do")
        return
    # None: the morning collection did not record its file names (an older collect.py), so full files published
    # during the day are left to tomorrow's collection rather than downloading every branch's full file again
    loaded = {r[0] for r in con.execute("SELECT name FROM loaded_files WHERE date=?", (day,))} or None
    slugs = [collect.slug_of(c) for c in a.chains] if a.chains else collect.all_chains()
    morning = morning_times(loaded)
    if not os.environ.get("IL_PROXY") and not collect.IN_ISRAEL:
        blocked = {collect.slug_of(c) for c in collect.BLOCKED_ABROAD}
        slugs = [s for s in slugs if s not in blocked]
        print("no IL_PROXY: the chains that block addresses outside Israel are left out")
    base = os.path.join(collect.HERE, "dumps-hourly", today.isoformat())
    stop = time.time() + a.minutes * 60
    total = {}
    for slug in slugs:
        ch = collect.SLUG_DIR.get(slug, slug.upper().replace("-", "_"))
        cdir = os.path.join(base, ch)
        os.makedirs(cdir, exist_ok=True)
        new = fetch_today(slug, collect.new_client(slug), cdir, today, loaded, morning, min(stop, time.time() + PER_CHAIN_SECONDS)) if time.time() < stop else 0
        files = sorted((n for n in os.listdir(cdir) if not n.endswith(".part") and not is_old(n, morning)),
                       key=lambda n: (file_time(n), n))
        rows = pr = errors = 0
        for n in files:
            p = os.path.join(cdir, n)
            try:
                if n.lower().startswith("promo"):
                    pr += load_promos(con, p, day)
                elif n.lower().startswith("price"):
                    rows += load_updates(con, p, day)
            except Exception as e:  # one broken file must not stop the rest
                errors += 1
                print(f"  ! {n}: {e}", file=sys.stderr)
        con.commit()
        total[ch] = (len(files), new, rows, pr, errors)
        print(f"{ch:32} files={len(files):5} new={new:4} price_rows={rows:8} promo_rows={pr:6} errors={errors}", flush=True)
    con.execute("CREATE TABLE IF NOT EXISTS hourly_runs(date TEXT, finished_at TEXT, files INTEGER, price_rows INTEGER)")
    con.execute("INSERT INTO hourly_runs VALUES(?,?,?,?)", (day, dt.datetime.now(IL).isoformat(timespec="seconds"),
                sum(v[0] for v in total.values()), sum(v[2] for v in total.values())))
    con.commit()
    con.close()
    print(f"Done: updates of {today} applied to {day}")

if __name__ == "__main__":
    main()
