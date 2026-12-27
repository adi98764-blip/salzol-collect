"""סל זול - a small copy of the price history, kept outside the server.

salzol.db is several GB and stays on the server. Its daily history points (table hist_points, a few MB a month) are
the one part that cannot be collected again if the server is lost, so they are saved as one file per month:
hist-YYYY-MM.csv.gz. publish.py puts them in the private branch server-state.

Usage: python history.py save <dir>    write the months of the last 130 days (the site shows 120)
       python history.py load <dir>    add the saved points to salzol.db (rows that exist stay as they are)
"""
import csv, datetime as dt, glob, gzip, io, os, sqlite3, sys

DB = os.path.join(os.environ.get("SALZOL_DATA") or ".", "salzol.db")

def save(con, folder):
    os.makedirs(folder, exist_ok=True)
    last = con.execute("SELECT MAX(date) FROM hist_points").fetchone()[0]
    since = (dt.date.fromisoformat(last) - dt.timedelta(days=130)).isoformat()[:7]
    months = [r[0] for r in con.execute("SELECT DISTINCT substr(date,1,7) FROM hist_points WHERE date>=? ORDER BY 1", (since,))]
    for old in glob.glob(os.path.join(folder, "hist-*.csv.gz")):
        os.remove(old)
    for m in months:
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerows(con.execute(
            "SELECT barcode, date, level, min, stores FROM hist_points WHERE substr(date,1,7)=? ORDER BY date, barcode", (m,)))
        # no time inside the file: a month that did not change is the same file tomorrow
        with open(os.path.join(folder, f"hist-{m}.csv.gz"), "wb") as f, gzip.GzipFile(filename="", fileobj=f, mode="wb", mtime=0) as g:
            g.write(buf.getvalue().encode())
    print(f"history: {len(months)} months saved to {folder}")

def load(con, folder):
    con.execute("CREATE TABLE IF NOT EXISTS hist_points(barcode TEXT, date TEXT, level REAL, min REAL, stores INTEGER, PRIMARY KEY(barcode, date))")
    n = 0
    for p in sorted(glob.glob(os.path.join(folder, "hist-*.csv.gz"))):
        with gzip.open(p, "rt", encoding="utf-8", newline="") as f:
            n += con.executemany("INSERT OR IGNORE INTO hist_points VALUES(?,?,?,?,?)", csv.reader(f)).rowcount
    con.commit()
    print(f"history: {n} points added")

if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("save", "load"):
        sys.exit(__doc__)
    {"save": save, "load": load}[sys.argv[1]](sqlite3.connect(DB), sys.argv[2])
