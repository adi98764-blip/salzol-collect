#!/usr/bin/env python3
"""סל זול - the only program on the server that can write to GitHub. Runs as the user salzol-push, who owns the key.

It never runs code from the site or from the collection: it takes the finished files, checks them, and pushes them.
install.sh copies it to /usr/local/lib/salzol (owned by root), so a change in the repository does not change it here.

Usage: publish.py fetch                  bring release (the site's approved source) and the product order
       publish.py check [--any-day]      check the built site against the live one, push nothing
       publish.py push                   check, then push to site-live (and to nisayon when it is a copy of site-live)
       publish.py report <text>          save the run's result to the private branch server-state
       publish.py done-today             exit code 0 when today's prices were already published
Only the Python standard library.
"""
import datetime as dt, io, json, os, re, shutil, subprocess, sys, tarfile, time
from zoneinfo import ZoneInfo

H = os.environ.get("SALZOL_HOME", "/srv/salzol")
REMOTE = os.environ.get("SALZOL_REMOTE", "git@github.com:adi98764-blip/salzol-prices.git")
PUSH, SITE, WORK = f"{H}/push", f"{H}/site", f"{H}/work"
REPO, BUILD = f"{PUSH}/repo.git", f"{WORK}/build"
OUT, STATE = f"{BUILD}/out", f"{PUSH}/state.json"
# The site's code as Adi approved it. main moves on before she sees it, so the server never builds main.
SOURCE = "release"
BOT = ["-c", "user.name=salzol-server", "-c", "user.email=salzol-server@users.noreply.github.com"]
# A site with far fewer branches, chains or products than the live one is a broken collection, not news.
MIN_STORES, MIN_PRODUCTS, MAX_CHAINS_LOST = 0.8, 0.9, 2
MAX_FILE, MAX_FILES = 25 * 2**20, 20000   # limits of Cloudflare Pages

class NoBranch(RuntimeError):
    """GitHub answered, but a branch we need is not there."""

def today():
    return dt.datetime.now(ZoneInfo("Asia/Jerusalem")).date().isoformat()

def git(*a, env=None, tries=1, cwd=None):
    e = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", **(env or {}))
    if os.path.exists(f"{PUSH}/.ssh/id_ed25519"):
        e["GIT_SSH_COMMAND"] = (f"ssh -i {PUSH}/.ssh/id_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes "
                                f"-o StrictHostKeyChecking=yes -o UserKnownHostsFile={PUSH}/.ssh/known_hosts")
    for i in range(tries):
        r = subprocess.run(["git", "--git-dir", REPO, *a], env=e, cwd=cwd, capture_output=True)
        if r.returncode == 0:
            return r.stdout
        if i + 1 < tries:
            time.sleep(15 * (i + 1))
    raise RuntimeError(f"git {a[0]}: {r.stderr.decode(errors='replace').strip()}")

def sha(ref):
    try:
        return git("rev-parse", "-q", "--verify", ref + "^{commit}").decode().strip()
    except RuntimeError:
        return None

def fetch_refs(must=(SOURCE, "site-live")):
    if not os.path.isdir(REPO):
        subprocess.run(["git", "init", "-q", "--bare", REPO], check=True)
    have = {l.split("refs/heads/")[1] for l in git("ls-remote", "--heads", REMOTE, tries=4).decode().splitlines()}
    for b in must:
        if b not in have:
            raise NoBranch(f"no branch {b} in the repository")
    refs = [b for b in (SOURCE, "site-live", "nisayon", "server-state") if b in have]
    git("fetch", "-q", "--depth", "1", "--no-tags", REMOTE, *[f"+refs/heads/{b}:refs/remotes/o/{b}" for b in refs], tries=4)
    for b in {"nisayon", "server-state"} - have:
        if sha(f"refs/remotes/o/{b}"):
            git("update-ref", "-d", f"refs/remotes/o/{b}")

def show(ref, path):
    return git("show", f"{ref}:{path}")

def write(path, b):
    with open(path + ".new", "wb") as f:
        f.write(b)
    os.replace(path + ".new", path)

def fetch():
    fetch_refs()
    new = f"{SITE}/src.new"
    shutil.rmtree(new, ignore_errors=True)
    with tarfile.open(fileobj=io.BytesIO(git("archive", f"refs/remotes/o/{SOURCE}", "site", "realbuild"))) as t:
        t.extractall(new, filter="data")
    shutil.rmtree(f"{SITE}/src", ignore_errors=True)
    os.replace(new, f"{SITE}/src")
    # The product order of the last published site. server-state is the shared copy: a site built by hand saves it there too.
    try:
        order = show("refs/remotes/o/server-state", "order.json")
    except RuntimeError:
        with open(f"{SITE}/src/realbuild/order.json", "rb") as f:
            order = f.read()
    if len(json.loads(order)) < 1000:
        raise RuntimeError("order.json is too short")
    write(f"{SITE}/order.json", order)
    print(f"site source: {SOURCE} {sha(f'refs/remotes/o/{SOURCE}')[:7]}, live now: {sha('refs/remotes/o/site-live')[:7]}")

def real(b):
    s = b.decode("utf-8")
    return json.loads(s[s.index("window.REAL=") + len("window.REAL="):].rstrip().rstrip(";"))

def summary(r):
    chains = {}
    for s, v in zip(r["S"], r["V"]):
        if v:
            chains[s[0]] = chains.get(s[0], 0) + 1
    return {"date": r["date"], "products": len(r["P"]), "stores": sum(chains.values()), "chains": chains}

def check(any_day=False):
    """The built site's summary; raises when it must not replace the live one."""
    bad, n = [], 0
    for root, dirs, files in os.walk(OUT):
        for x in dirs + files:
            p = os.path.join(root, x)
            if os.path.islink(p) or x == ".git":
                bad.append(f"{p}: links and .git are not allowed")
        for x in files:
            n += 1
            p = os.path.join(root, x)
            if not os.path.islink(p) and os.path.getsize(p) > MAX_FILE:
                bad.append(f"{p}: larger than 25 MB")
    if bad:
        raise RuntimeError("; ".join(bad[:5]))
    if n > MAX_FILES:
        raise RuntimeError(f"{n} files, more than Cloudflare Pages takes")
    live_files = set(git("ls-tree", "-r", "--name-only", "-z", "refs/remotes/o/site-live").decode().split("\0")) - {""}
    if n < 0.8 * len(live_files):
        bad.append(f"only {n} files, the live site has {len(live_files)}")
    for x in ("index.html", "real.js", "real.js.br", "api-data/core.json", "functions/_middleware.js", "sitemap.xml"):
        if not os.path.isfile(f"{OUT}/{x}"):
            bad.append(f"{x} is missing")
    if bad:
        raise RuntimeError("; ".join(bad))
    with open(f"{OUT}/real.js", "rb") as f:
        new = summary(real(f.read()))
    live = summary(real(show("refs/remotes/o/site-live", "real.js")))
    if new["date"] != today() and not any_day:
        bad.append(f"the prices are from {new['date']}, not from today ({today()})")
    if new["date"] < live["date"]:
        bad.append(f"the prices ({new['date']}) are older than the live site's ({live['date']})")
    if new["stores"] < MIN_STORES * live["stores"]:
        bad.append(f"{new['stores']} branches with prices, the live site has {live['stores']}")
    if new["products"] < MIN_PRODUCTS * live["products"]:
        bad.append(f"{new['products']} products, the live site has {live['products']}")
    gone = sorted(set(live["chains"]) - set(new["chains"]))
    if len(gone) > MAX_CHAINS_LOST:
        bad.append("chains without prices: " + ", ".join(gone))
    print(f"built: {new['date']}, {new['stores']} branches, {len(new['chains'])} chains, {new['products']} products")
    print(f"live:  {live['date']}, {live['stores']} branches, {len(live['chains'])} chains, {live['products']} products")
    for c, k in sorted(live["chains"].items()):
        if new["chains"].get(c, 0) < k / 2:
            print(f"  ! {c}: {new['chains'].get(c, 0)} branches, {k} on the live site")
    if bad:
        raise RuntimeError("not published: " + "; ".join(bad))
    return new

def commit(folder, message):
    """A commit with no parent holding the files of folder, as every published version of site-live."""
    idx = f"{PUSH}/index.tmp"
    if os.path.exists(idx):
        os.remove(idx)
    env = {"GIT_INDEX_FILE": idx}
    git("--work-tree", folder, "add", "-A", ".", env=env, cwd=folder)
    tree = git("write-tree", env=env).decode().strip()
    os.remove(idx)
    return git(*BOT, "commit-tree", tree, "-m", message).decode().strip()

def push_ref(new, branch):
    """Only replaces the version we compared with: someone else's newer push is never overwritten."""
    old = sha(f"refs/remotes/o/{branch}") or ""
    git("push", "-q", f"--force-with-lease=refs/heads/{branch}:{old}", REMOTE, f"{new}:refs/heads/{branch}", tries=3)
    git("update-ref", f"refs/remotes/o/{branch}", new)

def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}

def push():
    before = sha("refs/remotes/o/site-live")
    fetch_refs()
    if sha("refs/remotes/o/site-live") != before:
        raise RuntimeError("not published: the live site was changed by someone else during this run; the next run will include it")
    new = check()
    with open(f"{BUILD}/realbuild/order.json", "rb") as f:
        order = f.read()
    if len(json.loads(order)) < 1000:
        raise RuntimeError("not published: order.json is too short")
    trial = sha("refs/remotes/o/nisayon") == before
    c = commit(OUT, f"Site with prices from {new['date']}")
    push_ref(c, "site-live")
    write(f"{SITE}/order.json", order)
    write(STATE, json.dumps({"published": new["date"], "commit": c, "previous": before, "site": new}, ensure_ascii=False).encode())
    print(f"published {new['date']}: site-live {c} (before: {before})")
    if trial:
        try:
            push_ref(c, "nisayon")
        except RuntimeError as e:
            print(f"  ! trial site not updated: {e}", file=sys.stderr)
    else:
        print("the trial site (nisayon) has its own version, left as it is")

def report(text):
    """server-state (private repository): result of the run, product order, price history, the collection's log."""
    fetch_refs()
    d = f"{PUSH}/report.tmp"
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(f"{d}/history")
    for n in sorted(os.listdir(f"{WORK}/report/history")) if os.path.isdir(f"{WORK}/report/history") else []:
        p = f"{WORK}/report/history/{n}"
        if re.fullmatch(r"hist-\d{4}-\d\d\.csv\.gz", n) and not os.path.islink(p):
            shutil.copyfile(p, f"{d}/history/{n}")
    p = f"{WORK}/report/collect.log"
    if os.path.isfile(p) and not os.path.islink(p):
        with open(p, "rb") as f:
            f.seek(max(0, os.path.getsize(p) - 200_000))
            write(f"{d}/collect.log", f.read())
    shutil.copyfile(f"{SITE}/order.json", f"{d}/order.json")
    du = shutil.disk_usage(H)
    status = {"finished_at": dt.datetime.now(ZoneInfo("Asia/Jerusalem")).isoformat(timespec="seconds"), "result": text,
              "disk_free_gb": round(du.free / 1e9, 1), "last_published": load_state()}
    write(f"{d}/status.json", json.dumps(status, ensure_ascii=False, indent=1).encode())
    push_ref(commit(d, f"{status['finished_at'][:16]} {text}"[:200]), "server-state")
    shutil.rmtree(d)
    if dt.date.today().weekday() == 6:   # yesterday's versions of the site pile up in our copy
        git("reflog", "expire", "--expire=now", "--all")
        git("-c", "pack.windowMemory=100m", "-c", "pack.threads=1", "gc", "-q", "--prune=now")

def main():
    a = sys.argv[1:]
    try:
        if a == ["fetch"]: fetch()
        elif a in (["check"], ["check", "--any-day"]): check("--any-day" in a); print("the built site is good")
        elif a == ["push"]: push()
        elif len(a) == 2 and a[0] == "report": report(a[1])
        elif a == ["done-today"]: return 0 if load_state().get("published") == today() else 1
        else: sys.exit(__doc__)
    except (RuntimeError, OSError, ValueError, KeyError) as e:
        print(f"! {e}", file=sys.stderr)
        return 3 if isinstance(e, NoBranch) else 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
