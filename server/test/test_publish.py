"""The checks that stand between a bad day and the public site. Usage: python3 server/test/test_publish.py
Everything happens in a temporary folder with a local copy of the repository's layout; GitHub is never reached."""
import importlib.util, io, json, os, subprocess, sys, tempfile, contextlib

T = tempfile.mkdtemp()
os.environ.update(SALZOL_HOME=f"{T}/srv", SALZOL_REMOTE=f"{T}/remote.git")
spec = importlib.util.spec_from_file_location("publish", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "publish.py"))
pub = importlib.util.module_from_spec(spec); spec.loader.exec_module(pub)
CH = ["א", "ב", "ג", "ד", "ה"]
ORDER = [[str(i), None, "x"] for i in range(1200)]

def sh(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

def site(d, date, per_chain=10, chains=CH, products=100, mark=""):
    for x in ("api-data", "functions"):
        os.makedirs(f"{d}/{x}", exist_ok=True)
    S = [[c, "city", str(i)] for c in chains for i in range(per_chain)]
    R = {"date": date, "S": S, "V": ["#"] * len(S), "P": [[mark]] * products}
    for n, b in {"index.html": "<html>", "real.js": "window.REAL=" + json.dumps(R) + ";", "real.js.br": "x", "api-data/core.json": "{}",
                 "functions/_middleware.js": "//", "sitemap.xml": "<x/>"}.items():
        with open(f"{d}/{n}", "w") as f: f.write(b)

def branch(name, fill, mark=""):
    d = tempfile.mkdtemp(dir=T)
    fill(d)
    sh("git", "init", "-q", "-b", name, d)
    sh("git", "add", "-A", cwd=d)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "t" + mark, cwd=d)
    sh("git", "push", "-qf", f"{T}/remote.git", name, cwd=d)

def head(b):
    return sh("git", "--git-dir", f"{T}/remote.git", "rev-parse", b)

def built(**k):
    pub.shutil.rmtree(pub.BUILD, ignore_errors=True)
    site(pub.OUT, **{"date": pub.today(), **k})
    os.makedirs(f"{pub.BUILD}/realbuild")
    with open(f"{pub.BUILD}/realbuild/order.json", "w") as f: json.dump(ORDER, f)

def run(*a):
    out = io.StringIO()
    sys.argv = ["publish.py", *a]
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = pub.main()
    return rc, out.getvalue()

def main_branch(d):
    os.makedirs(f"{d}/site"); os.makedirs(f"{d}/realbuild")
    with open(f"{d}/site/index.html", "w") as f: f.write("<html>")
    with open(f"{d}/realbuild/order.json", "w") as f: json.dump(ORDER, f)

n = 0
def ok(what, cond, info=""):
    global n
    n += 1
    print(("ok   " if cond else "FAIL ") + what + ("" if cond else f"\n{info}"))
    if not cond: sys.exit(1)

sh("git", "init", "-q", "--bare", f"{T}/remote.git")
for d in (pub.PUSH, pub.SITE, pub.WORK): os.makedirs(d)
branch("main", lambda d: (main_branch(d), open(f"{d}/site/index.html", "w").write("not approved")))
branch("site-live", lambda d: site(d, "2026-01-01"))
sh("git", "--git-dir", f"{T}/remote.git", "branch", "-f", "nisayon", "site-live")
live = head("site-live")
rc, o = run("fetch"); ok("no release branch: stops with its own exit code, main is not used instead", rc == 3 and "no branch release" in o and not os.path.exists(f"{pub.SITE}/src"), o)
branch("release", main_branch)
rc, o = run("fetch"); ok("fetch: site source and product order arrive", rc == 0 and len(json.load(open(f"{pub.SITE}/order.json"))) == 1200, o)

for what, k, word in [
    ("yesterday's prices", {"date": "2026-01-02"}, "not from today"),
    ("half of the branches", {"per_chain": 5}, "branches with prices"),
    ("three chains missing", {"chains": CH[:2], "per_chain": 25}, "chains without prices"),
    ("products missing", {"products": 50}, "products, the live site"),
]:
    built(**k); rc, o = run("push"); ok(f"refused: {what}", rc == 1 and word in o and head("site-live") == live, o)
built(); os.symlink("/etc/passwd", f"{pub.OUT}/x"); rc, o = run("push"); ok("refused: a link inside the site", rc == 1 and head("site-live") == live, o)
built(); os.remove(f"{pub.OUT}/real.js.br"); rc, o = run("push"); ok("refused: a missing file", rc == 1 and head("site-live") == live, o)
built(date="2026-01-02"); rc, o = run("check", "--any-day"); ok("test mode accepts an older day and pushes nothing", rc == 0 and head("site-live") == live, o)
ok("nothing published today yet", run("done-today")[0] == 1)

ok("the site is built from release, not from main", open(f"{pub.SITE}/src/site/index.html").read() == "<html>")
approved = head("release")
built(mark="1"); rc, o = run("push"); first = head("site-live")
ok("a good site is published, the trial site with it", rc == 0 and first != live and head("nisayon") == first, o)
ok("one version without older ones behind it", sh("git", "--git-dir", f"{T}/remote.git", "rev-list", "--count", "site-live") == "1")
ok("main and release are untouched", rc == 0 and head("release") == approved and sh("git", "--git-dir", f"{T}/remote.git", "log", "-1", "--format=%s", "main") == "t")
ok("the second run of the day has nothing to do", run("done-today")[0] == 0)

branch("site-live", lambda d: site(d, pub.today(), mark="by hand"), "2"); other = head("site-live")
built(mark="2"); rc, o = run("push"); ok("someone else published during the run: their version stays", rc == 1 and head("site-live") == other, o)
branch("nisayon", lambda d: site(d, pub.today(), mark="trial"), "3"); trial = head("nisayon")
run("fetch"); rc, o = run("push"); ok("a trial site with its own version is left alone", rc == 0 and head("site-live") != other and head("nisayon") == trial, o)

os.makedirs(f"{pub.WORK}/report/history")
for x in ("hist-2026-12.csv.gz", "evil.sh"):
    with open(f"{pub.WORK}/report/history/{x}", "w") as f: f.write("x")
rc, o = run("report", "published"); ls = sh("git", "--git-dir", f"{T}/remote.git", "ls-tree", "-r", "--name-only", "server-state").split()
ok("report: status, order and history only", rc == 0 and ls == ["history/hist-2026-12.csv.gz", "order.json", "status.json"], o + str(ls))
rc, o = run("report", "failed"); ok("report again", rc == 0, o)
print(f"{n} checks passed")
