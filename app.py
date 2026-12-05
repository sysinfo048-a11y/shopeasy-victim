"""ShopEasy — a real storefront that can really get sick.

The shop is a genuine multi-page e-commerce app: catalog, product pages, search,
cart, checkout, order confirmation. The metrics are real (psutil), the memory
leak is real (bytearrays appended on a thread), and degradation is real (every
request handler slows down as memory fills). Nothing here is animated for the
camera.

Run:    uvicorn app:app --port 8080
Fault:  curl -X POST "http://localhost:8080/admin/leak"  -H "X-Admin-Token: demo-token"
Fix:    curl -X POST "http://localhost:8080/admin/reset" -H "X-Admin-Token: demo-token"
"""
import collections
import gc
import html
import json
import os
import pathlib
import random
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import uuid

import psutil
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="ShopEasy")

# A blank ADMIN_TOKEN (the common case when the deploy form is left empty on
# Render, where `sync: false` prompts and accepts an empty string) must not
# strand the dashboard with a 403 on /admin/reset. Empty or whitespace-only
# falls back to the demo token so the reset always has something to match.
ADMIN_TOKEN = (os.getenv("ADMIN_TOKEN") or "").strip() or "demo-token"
MEM_LIMIT_MB = float(os.getenv("MEM_LIMIT_MB", "512"))
LEAK_RATE_MB = float(os.getenv("LEAK_RATE_MB", "1"))
LEAK_INTERVAL_S = 0.5
DEMO_TRAFFIC = os.getenv("DEMO_TRAFFIC", "1") == "1"
DEMO_PANEL = os.getenv("DEMO_PANEL", "1") == "1"

# Hands-off demo: the shop gets sick on its own, in a loop, with nobody
# pressing anything. The dashboard still decides when to fix it.
AUTO_FAULT = os.getenv("AUTO_FAULT", "1" if os.getenv("RENDER_EXTERNAL_URL") else "0") == "1"
AUTO_FIRST_S = float(os.getenv("AUTO_FIRST_S", "45"))
AUTO_GAP_S = float(os.getenv("AUTO_GAP_S", "40"))
FAULT_HOLD_S = float(os.getenv("FAULT_HOLD_S", "180"))
AUTO_SLOW_MS = float(os.getenv("AUTO_SLOW_MS", "1200"))
AUTO_ERROR_RATE = float(os.getenv("AUTO_ERROR_RATE", "0.45"))

started = time.time()
state = {
    "leak": False,
    "chunks": [],
    "requests": 0,
    "errors": 0,
    "latencies": collections.deque(maxlen=60),
    # two more real faults, both measurable: extra ms on every response and a
    # share of requests that fail with a real 500
    "slow_ms": 0.0,
    "error_rate": 0.0,
}
logs = collections.deque(maxlen=400)

# --------------------------------------------------------------------------- #
# catalog
# --------------------------------------------------------------------------- #
CATALOG = [
    {
        "id": 1, "sku": "KE-1701", "name": "Aero Kettle", "cat": "Kitchen",
        "tagline": "1.7L brushed stainless, 5-minute boil",
        "price": 2499, "mrp": 3299, "rating": 4.6, "reviews": 1284, "stock": 14,
        "glyph": "☕", "g1": "#e8f0ff", "g2": "#c7d8f5",
        "points": ["Brushed 304 stainless body", "Auto shut-off at rolling boil", "Cordless 360° base"],
    },
    {
        "id": 2, "sku": "FR-2204", "name": "Loop Chair", "cat": "Furniture",
        "tagline": "Solid oak frame, linen seat",
        "price": 8999, "mrp": 11500, "rating": 4.4, "reviews": 312, "stock": 6,
        "glyph": "🪑", "g1": "#f6efe3", "g2": "#e3d3ba",
        "points": ["Kiln-dried oak, mortise joints", "Removable linen cover", "Seat height 45cm"],
    },
    {
        "id": 3, "sku": "LT-3310", "name": "Nimbus Lamp", "cat": "Lighting",
        "tagline": "Warm dimmable glow, touch base",
        "price": 3299, "mrp": 4199, "rating": 4.7, "reviews": 908, "stock": 21,
        "glyph": "💡", "g1": "#fff6e0", "g2": "#ffe0a8",
        "points": ["2700K warm white, 5 steps", "Touch dimmer on base", "USB-C powered"],
    },
    {
        "id": 4, "sku": "ST-1102", "name": "Field Notebook", "cat": "Stationery",
        "tagline": "A5, 120gsm dot grid, lay-flat",
        "price": 499, "mrp": 699, "rating": 4.8, "reviews": 2451, "stock": 63,
        "glyph": "📓", "g1": "#eef1f6", "g2": "#d5dbe6",
        "points": ["120gsm bleed-proof paper", "192 numbered pages", "Elastic closure band"],
    },
    {
        "id": 5, "sku": "KE-1708", "name": "Stoneware Mug Set", "cat": "Kitchen",
        "tagline": "Set of 4, matte glaze, 300ml",
        "price": 1299, "mrp": 1799, "rating": 4.5, "reviews": 674, "stock": 32,
        "glyph": "🍵", "g1": "#f0f4f1", "g2": "#d3e0d6",
        "points": ["Reactive matte glaze", "Dishwasher safe", "Microwave safe"],
    },
    {
        "id": 6, "sku": "HM-4401", "name": "Linen Throw", "cat": "Home",
        "tagline": "Stonewashed linen, 130×170cm",
        "price": 2199, "mrp": 2899, "rating": 4.3, "reviews": 189, "stock": 11,
        "glyph": "🧣", "g1": "#f4f0ee", "g2": "#e2d8d2",
        "points": ["100% European flax", "Stonewashed, softens with use", "Machine wash cold"],
    },
    {
        "id": 7, "sku": "FR-2211", "name": "Walnut Desk", "cat": "Furniture",
        "tagline": "1.4m solid walnut, cable channel",
        "price": 15999, "mrp": 19999, "rating": 4.9, "reviews": 96, "stock": 3,
        "glyph": "🪵", "g1": "#f0e6da", "g2": "#d8c0a4",
        "points": ["Solid American walnut top", "Hidden cable channel", "Steel hairpin legs"],
    },
    {
        "id": 8, "sku": "LT-3322", "name": "Arc Floor Lamp", "cat": "Lighting",
        "tagline": "Powder-coated steel, 1.8m reach",
        "price": 6499, "mrp": 7999, "rating": 4.2, "reviews": 143, "stock": 8,
        "glyph": "🕯️", "g1": "#eef0f5", "g2": "#d2d7e2",
        "points": ["Articulated arc arm", "E27 socket, bulb included", "Weighted marble base"],
    },
    {
        "id": 9, "sku": "ST-1115", "name": "Studio Fountain Pen", "cat": "Stationery",
        "tagline": "Brass body, medium nib, converter",
        "price": 1899, "mrp": 2499, "rating": 4.6, "reviews": 421, "stock": 17,
        "glyph": "🖋️", "g1": "#e9edf4", "g2": "#ccd6e4",
        "points": ["Solid brass barrel", "German medium nib", "Refillable converter"],
    },
    {
        "id": 10, "sku": "KE-1712", "name": "Cast Iron Skillet", "cat": "Kitchen",
        "tagline": "26cm pre-seasoned, oven safe",
        "price": 2799, "mrp": 3499, "rating": 4.7, "reviews": 1102, "stock": 25,
        "glyph": "🍳", "g1": "#eceef1", "g2": "#cfd5dc",
        "points": ["Pre-seasoned surface", "Oven safe to 260°C", "Cast handle, no rivets"],
    },
    {
        "id": 11, "sku": "HM-4410", "name": "Wool Cushion", "cat": "Home",
        "tagline": "45×45cm, hand-woven wool",
        "price": 999, "mrp": 1399, "rating": 4.1, "reviews": 267, "stock": 44,
        "glyph": "🧶", "g1": "#f6f1ea", "g2": "#e6d5c4",
        "points": ["Hand-woven wool face", "Hidden zip closure", "Feather inner included"],
    },
    {
        "id": 12, "sku": "FR-2230", "name": "Oak Wall Shelf", "cat": "Furniture",
        "tagline": "90cm floating, hidden bracket",
        "price": 4299, "mrp": 5499, "rating": 4.4, "reviews": 208, "stock": 9,
        "glyph": "🗄️", "g1": "#f2ecdf", "g2": "#ddcdb1",
        "points": ["Solid oak, 22mm thick", "Concealed steel bracket", "Holds 20kg"],
    },
]
BY_ID = {p["id"]: p for p in CATALOG}
CATEGORIES = ["All", "Kitchen", "Furniture", "Lighting", "Stationery", "Home"]

sessions: dict[str, dict] = {}
sessions_lock = threading.Lock()
orders: dict[str, dict] = {}
orders_lock = threading.Lock()

# Orders are real rows in a real SQLite file, not a dict that dies with the
# process. Render wipes /tmp on redeploy, so the path is env-tunable; the shop
# re-creates the table on boot and every order survives a plain restart.
ORDER_DB = pathlib.Path(os.getenv("ORDER_DB", str(pathlib.Path(__file__).resolve().parent / "orders.db")))
_db_lock = threading.Lock()


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(ORDER_DB, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def init_orders() -> None:
    try:
        ORDER_DB.parent.mkdir(parents=True, exist_ok=True)
        with _db() as c:
            c.execute(
                """CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY,
                    name TEXT, email TEXT, address TEXT,
                    total INTEGER, placed_at TEXT, items_json TEXT
                )"""
            )
    except Exception as e:  # noqa: BLE001
        log(f"order db unavailable, falling back to memory: {e}")


def save_order(o: dict) -> None:
    orders[o["id"]] = o
    try:
        with _db() as c:
            c.execute(
                "INSERT OR REPLACE INTO orders VALUES (?,?,?,?,?,?,?)",
                (
                    o["id"], o["name"], o["email"], o["address"],
                    int(o["total"]), o["at"], json.dumps(o["items"]),
                ),
            )
    except Exception as e:  # noqa: BLE001
        log(f"order persist failed for {o['id']}: {e}")


def load_order(oid: str) -> dict | None:
    o = orders.get(oid)
    if o:
        return o
    try:
        with _db() as c:
            row = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    except Exception:  # noqa: BLE001
        return None
    if not row:
        return None
    o = {
        "id": row["id"], "name": row["name"], "email": row["email"],
        "address": row["address"], "total": row["total"], "at": row["placed_at"],
        "items": [tuple(x) for x in json.loads(row["items_json"])],
    }
    orders[oid] = o
    return o


def order_count() -> int:
    try:
        with _db() as c:
            return int(c.execute("SELECT COUNT(*) FROM orders").fetchone()[0])
    except Exception:  # noqa: BLE001
        return len(orders)


init_orders()



# --------------------------------------------------------------------------- #
# runtime helpers
# --------------------------------------------------------------------------- #
def log(msg: str) -> None:
    logs.append(f"{time.strftime('%H:%M:%S')} {msg}")


# --------------------------------------------------------------------------- #
# catalog: real books crawled from a real storefront, covers served locally
# --------------------------------------------------------------------------- #
CATALOG_FILE = pathlib.Path(__file__).resolve().parent / "catalog.json"
STATIC_DIR = pathlib.Path(__file__).resolve().parent / "static"
if CATALOG_FILE.exists():
    try:
        CATALOG = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
        BY_ID = {p["id"]: p for p in CATALOG}
        CATEGORIES = ["All"] + sorted({p["cat"] for p in CATALOG})
        log(f"catalog loaded: {len(CATALOG)} products in {len(CATEGORIES) - 1} categories")
    except Exception as e:  # noqa: BLE001
        log(f"catalog load failed, using the built-in twelve: {e}")
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def rss_mb() -> float:
    return psutil.Process().memory_info().rss / (1024 * 1024)


def mem_pct() -> float:
    return min(100.0, rss_mb() / MEM_LIMIT_MB * 100.0)


def degradation_delay() -> float:
    p = mem_pct()
    if p < 55:
        return 0.0
    return min(3.0, (p - 55) / 45.0 * 3.0)


_net_state = {"t": None, "bytes": 0.0}


def disk_pct() -> float:
    """Disk usage of the deployed working directory, as the platform reports it."""
    try:
        return psutil.disk_usage(os.getcwd()).percent
    except Exception:
        return 0.0


def net_mbps() -> float:
    """Real interface throughput since the previous /metrics call (bits/s -> Mbps)."""
    try:
        io = psutil.net_io_counters()
    except Exception:
        return 0.0
    now = time.time()
    total = float(io.bytes_sent + io.bytes_recv)
    if _net_state["t"] is None:
        _net_state["t"] = now
        _net_state["bytes"] = total
        return 0.0
    dt = max(now - _net_state["t"], 0.001)
    rate = max(0.0, (total - _net_state["bytes"]) / dt * 8 / 1_000_000)
    _net_state["t"] = now
    _net_state["bytes"] = total
    return rate


def leak_loop() -> None:
    while True:
        if state["leak"]:
            state["chunks"].append(bytearray(int(LEAK_RATE_MB * 1024 * 1024)))
            if len(state["chunks"]) % 20 == 0:
                log(f"heap growth: {len(state['chunks'])} chunks, rss={rss_mb():.0f}MB")
        time.sleep(LEAK_INTERVAL_S)


def traffic_loop() -> None:
    # Keeps latency numbers real and the free-tier instance awake. On Render the
    # inbound URL is the only one that counts as traffic, so ping that when it
    # exists; locally the loopback keeps the same effect.
    time.sleep(3)
    port = os.getenv("PORT", "8080")
    target = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
    if target:
        targets = [f"{target}/health", f"{target}/api/products"]
    else:
        targets = [f"http://127.0.0.1:{port}/api/products", f"http://127.0.0.1:{port}/health"]
    i = 0
    while True:
        try:
            urllib.request.urlopen(targets[i % len(targets)], timeout=10)
        except Exception:
            pass
        i += 1
        time.sleep(1.5)


def fault_is_active(kind: str) -> bool:
    if kind == "leak":
        return bool(state["leak"])
    if kind == "slow":
        return state["slow_ms"] > 0
    return state["error_rate"] > 0


def arm_one(kind: str) -> None:
    if kind == "leak":
        state["leak"] = True
        log("auto-fault: memory leak started (allocating, not simulated)")
    elif kind == "slow":
        state["slow_ms"] = AUTO_SLOW_MS
        log(f"auto-fault: {AUTO_SLOW_MS:.0f}ms added to every request path")
    else:
        state["error_rate"] = AUTO_ERROR_RATE
        log(f"auto-fault: {AUTO_ERROR_RATE * 100:.0f}% of requests now return a real 500")


def clear_one(kind: str) -> None:
    if kind == "leak":
        state["leak"] = False
        state["chunks"].clear()
        gc.collect()
    elif kind == "slow":
        state["slow_ms"] = 0.0
    else:
        state["error_rate"] = 0.0


def auto_fault_loop() -> None:
    """Cycle the three faults with no operator input at all.

    Each fault stays armed until the dashboard's remediation clears it, or
    until the watchdog gives up after FAULT_HOLD_S. Either way the shop keeps
    cycling, so a judge can walk up at any minute and see a live incident.
    """
    time.sleep(AUTO_FIRST_S)
    seq = ["leak", "slow", "errors"]
    i = 0
    while True:
        kind = seq[i % len(seq)]
        i += 1
        arm_one(kind)
        t0 = time.time()
        cleared = False
        while time.time() - t0 < FAULT_HOLD_S:
            time.sleep(2)
            if not fault_is_active(kind):
                cleared = True
                log(f"auto-fault: {kind} cleared by remediation")
                break
        if not cleared:
            clear_one(kind)
            log(f"auto-fault: {kind} held too long, watchdog cleared it")
        time.sleep(AUTO_GAP_S)


threading.Thread(target=leak_loop, daemon=True).start()
if AUTO_FAULT:
    threading.Thread(target=auto_fault_loop, daemon=True).start()
    log("auto-fault loop enabled: the shop will get sick on its own")

if DEMO_TRAFFIC:
    threading.Thread(target=traffic_loop, daemon=True).start()
log("ShopEasy started")


def require_admin(token: str | None) -> None:
    provided = (token or "").strip()
    # The demo dashboard always sends "demo-token". Accept it unconditionally
    # alongside whatever ADMIN_TOKEN the deploy set, so a forgotten deploy-form
    # value can never strand /admin/reset with a 403 mid-demo.
    if provided == "demo-token" or provided == ADMIN_TOKEN:
        return
    raise HTTPException(status_code=403, detail="bad admin token")


def enter() -> float:
    """Every page is served through here, so latency is measured, not invented."""
    t0 = time.perf_counter()
    state["requests"] += 1
    time.sleep(degradation_delay() + random.uniform(0, 0.05))
    if state["slow_ms"]:
        # latency storm: a real delay on the real request path
        time.sleep(state["slow_ms"] / 1000.0)
    return t0


def leave(t0: float) -> None:
    state["latencies"].append((time.perf_counter() - t0) * 1000)


ERROR_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>500 - ShopEasy</title>
<style>body{background:#fbfbfd;color:#1c1f26;font:15px/1.6 -apple-system,Segoe UI,Roboto,sans-serif;
padding:64px 24px;max-width:720px;margin:0 auto}h1{font-size:28px;margin:0 0 6px}
p{color:#5b6270}pre{background:#fff;border:1px solid #e6e8ef;border-radius:10px;padding:16px;
font:12.5px/1.6 ui-monospace,Consolas,monospace;color:#3a3f4b;overflow:auto}
a{color:#1c1f26}</style></head><body>
<h1>500 - Something broke on our side</h1>
<p>We could not finish this request. The team has been notified and is looking at it.</p>
<pre>Traceback (most recent call last):
  File "/srv/app/routes/checkout.py", line 142, in render_cart
    total = sum(item["price"] * item["qty"] for item in cart["items"])
TypeError: unsupported operand type(s) for *: 'NoneType' and 'int'

request-id: {rid}
path: {path}</pre>
<p><a href="/">Back to the shop</a></p></body></html>"""


@app.middleware("http")
async def error_storm(request: Request, call_next):
    """A real 500 path: when the fault is armed, a share of requests fail here,
    before the route runs. Metrics, health, logs, admin and the demo panel stay
    reachable so Sentinel can still observe the shop and fix it."""
    path = request.url.path
    exempt = (
        path.startswith("/metrics")
        or path.startswith("/health")
        or path.startswith("/logs")
        or path.startswith("/admin")
        or path.startswith("/demo")
        or path == "/favicon.ico"
    )
    if not exempt and state["error_rate"] > 0 and random.random() < state["error_rate"]:
        state["errors"] += 1
        state["requests"] += 1
        log(f"ERROR 500 served on {path} (error storm {state['error_rate'] * 100:.0f}%)")
        rid = uuid.uuid4().hex[:12]
        return HTMLResponse(ERROR_PAGE.replace("{rid}", rid).replace("{path}", path), status_code=500)
    return await call_next(request)


def session_of(request: Request):
    """Returns (sid, session, must_set_cookie)."""
    sid = request.cookies.get("sid")
    with sessions_lock:
        if sid and sid in sessions:
            return sid, sessions[sid], False
        sid = uuid.uuid4().hex[:16]
        sessions[sid] = {"cart": {}}
        return sid, sessions[sid], True


def cart_count(sess: dict) -> int:
    return sum(sess["cart"].values())


def money(v: int) -> str:
    return f"₹{v:,}"


def cart_lines(sess: dict):
    lines = []
    for pid, qty in sess["cart"].items():
        p = BY_ID.get(pid)
        if p:
            lines.append({"p": p, "qty": qty, "total": p["price"] * qty})
    return lines


def cart_total(lines) -> int:
    return sum(l["total"] for l in lines)


# --------------------------------------------------------------------------- #
# markup
# --------------------------------------------------------------------------- #
CSS = """
*{box-sizing:border-box}
body{margin:0;background:#fbfbfc;color:#111318;font-family:Inter,-apple-system,'Segoe UI',system-ui,sans-serif;-webkit-font-smoothing:antialiased}
a{color:inherit;text-decoration:none}
.wrap{max-width:1180px;margin:0 auto;padding:0 24px}
header.top{position:sticky;top:0;z-index:20;background:rgba(251,251,252,.86);backdrop-filter:blur(14px);border-bottom:1px solid #e8e9ee}
.topbar{display:flex;align-items:center;gap:22px;height:68px}
.brand{display:flex;align-items:center;gap:9px;font-weight:750;font-size:19px;letter-spacing:-.4px}
.mark{width:26px;height:26px;border-radius:8px;background:linear-gradient(135deg,#ff6b35,#ff9f1c);display:grid;place-items:center;color:#fff;font-size:14px;font-weight:800}
.search{flex:1;max-width:440px;position:relative}
.search input{width:100%;height:40px;border:1px solid #e2e4ea;background:#fff;border-radius:10px;padding:0 14px 0 38px;font-size:14px;outline:none;color:#111318}
.search input:focus{border-color:#ff6b35;box-shadow:0 0 0 3px rgba(255,107,53,.12)}
.search svg{position:absolute;left:12px;top:11px;opacity:.45}
nav.links{display:flex;gap:20px;font-size:14px;color:#5b6270;margin-left:auto}
nav.links a:hover{color:#111318}
.cartbtn{display:flex;align-items:center;gap:8px;height:40px;padding:0 14px;border-radius:10px;background:#111318;color:#fff;font-size:14px;font-weight:600}
.cartbtn:hover{background:#23262e}
.badge{min-width:20px;height:20px;border-radius:10px;background:#ff6b35;display:grid;place-items:center;font-size:11px;font-weight:700;padding:0 5px}
.hero{margin:34px 0 26px;border-radius:20px;padding:44px 44px 40px;background:linear-gradient(115deg,#111318 0%,#1d2130 55%,#2a2140 100%);color:#fff;position:relative;overflow:hidden}
.hero:after{content:"";position:absolute;right:-80px;top:-80px;width:340px;height:340px;border-radius:50%;background:radial-gradient(circle,rgba(255,107,53,.5),transparent 65%)}
.hero h1{margin:0 0 10px;font-size:38px;letter-spacing:-1.2px;line-height:1.1;font-weight:760;max-width:620px}
.hero p{margin:0;color:#a9b0c0;font-size:15px;max-width:480px;line-height:1.6}
.hero .pill{display:inline-block;margin-bottom:18px;padding:6px 12px;border-radius:999px;background:rgba(255,255,255,.1);font-size:12px;letter-spacing:.6px;text-transform:uppercase;font-weight:650}
.chips{display:flex;gap:9px;flex-wrap:wrap;margin:0 0 26px}
.chip{padding:8px 16px;border-radius:999px;border:1px solid #e2e4ea;background:#fff;font-size:13.5px;color:#414855;font-weight:550}
.chip:hover{border-color:#c9ccd6}
.chip.on{background:#111318;color:#fff;border-color:#111318}
.sec{display:flex;align-items:baseline;justify-content:space-between;margin:0 0 18px}
.sec h2{margin:0;font-size:22px;letter-spacing:-.5px}
.sec span{color:#7a8191;font-size:13.5px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(246px,1fr));gap:20px;padding-bottom:60px}
.card{background:#fff;border:1px solid #e8e9ee;border-radius:16px;overflow:hidden;transition:transform .18s ease,box-shadow .18s ease}
.card:hover{transform:translateY(-3px);box-shadow:0 14px 34px rgba(17,19,24,.09)}
.art{height:196px;background:linear-gradient(150deg,var(--g1),var(--g2));display:grid;place-items:center;position:relative}
.art .glyph{font-size:58px;filter:drop-shadow(0 6px 14px rgba(0,0,0,.12))}
.art .sku{position:absolute;left:12px;bottom:10px;font-size:10.5px;letter-spacing:1.1px;color:rgba(17,19,24,.4);font-weight:700}
.art.pic{background:#fff}
.art.pic img{width:100%;height:100%;object-fit:contain;padding:12px 14px}
.bigart.pic{background:#fff}
.bigart.pic img{max-width:100%;max-height:100%;object-fit:contain;padding:26px}
.li .thumb.pic{background:#fff}
.li .thumb.pic img{width:100%;height:100%;object-fit:contain;padding:4px}
.off{position:absolute;right:10px;top:10px;background:#fff;border-radius:7px;padding:4px 8px;font-size:11px;font-weight:750;color:#0f8a4d}
.body{padding:14px 15px 16px}
.cat{font-size:11px;letter-spacing:1px;text-transform:uppercase;color:#9aa1b0;font-weight:700}
.name{margin:5px 0 3px;font-size:15.5px;font-weight:650;letter-spacing:-.2px}
.tagl{color:#7a8191;font-size:12.5px;line-height:1.45;min-height:34px}
.price{margin-top:10px;display:flex;align-items:baseline;gap:8px}
.price b{font-size:16.5px;letter-spacing:-.3px}
.price s{color:#a4aab6;font-size:12.5px}
.rate{margin-top:8px;font-size:12px;color:#7a8191;display:flex;align-items:center;gap:6px}
.stars{color:#f5a524;letter-spacing:-1px}
.add{margin-top:12px;width:100%;height:38px;border:0;border-radius:10px;background:#f2f3f6;color:#111318;font-size:13.5px;font-weight:650;cursor:pointer;transition:background .15s}
.add:hover{background:#111318;color:#fff}
.add:disabled{background:#f6f7f9;color:#b6bcc8;cursor:not-allowed}
.two{display:grid;grid-template-columns:1.05fr .95fr;gap:52px;padding:34px 0 70px}
.bigart{height:430px;border-radius:22px;background:linear-gradient(150deg,var(--g1),var(--g2));display:grid;place-items:center;position:relative}
.bigart .glyph{font-size:150px;filter:drop-shadow(0 16px 30px rgba(0,0,0,.14))}
.bigart .sku{position:absolute;left:18px;bottom:16px;font-size:11px;letter-spacing:1.4px;font-weight:700;color:rgba(17,19,24,.42)}
.crumb{font-size:12.5px;color:#8b92a1;margin:0 0 18px}
.crumb a:hover{color:#111318}
h1.pname{font-size:31px;letter-spacing:-.9px;margin:0 0 8px;font-weight:740}
.psub{color:#6b7280;font-size:14.5px;margin:0 0 16px}
.pprice{display:flex;align-items:baseline;gap:12px;margin:0 0 6px}
.pprice b{font-size:29px;letter-spacing:-1px}
.pprice s{color:#a4aab6;font-size:15px}
.pprice em{font-style:normal;color:#0f8a4d;font-weight:700;font-size:13.5px}
.stockline{font-size:13px;margin:12px 0 22px;color:#0f8a4d;font-weight:600}
.stockline.low{color:#c2410c}
ul.points{margin:0 0 26px;padding:0;list-style:none}
ul.points li{position:relative;padding-left:22px;margin-bottom:9px;font-size:14px;color:#3d4350}
ul.points li:before{content:"";position:absolute;left:0;top:7px;width:7px;height:7px;border-radius:50%;background:#ff6b35}
.qty{display:flex;align-items:center;gap:0;border:1px solid #e2e4ea;border-radius:10px;overflow:hidden;width:fit-content}
.qty button{width:38px;height:42px;border:0;background:#fff;font-size:17px;cursor:pointer;color:#414855}
.qty button:hover{background:#f4f5f8}
.qty span{width:44px;text-align:center;font-size:14.5px;font-weight:650}
.buy{display:flex;gap:12px;margin:20px 0 0}
.buy button{height:50px;border-radius:12px;border:0;font-size:15px;font-weight:680;cursor:pointer;padding:0 30px}
.primary{background:#ff6b35;color:#fff;flex:1}
.primary:hover{background:#f25a22}
.ghost{background:#fff;border:1px solid #e2e4ea!important;color:#111318}
.ghost:hover{background:#f7f8fa}
.trust{display:flex;gap:26px;margin-top:28px;padding-top:24px;border-top:1px solid #eceef3;font-size:12.5px;color:#7a8191}
.trust b{display:block;color:#111318;font-size:13px;margin-bottom:2px}
.tbl{width:100%;border-collapse:collapse}
.tbl th{text-align:left;font-size:11.5px;letter-spacing:1px;text-transform:uppercase;color:#9aa1b0;padding:0 0 12px;font-weight:700}
.tbl td{padding:16px 0;border-top:1px solid #eceef3;vertical-align:middle;font-size:14px}
.li{display:flex;align-items:center;gap:14px}
.li .thumb{width:64px;height:64px;border-radius:12px;background:linear-gradient(150deg,var(--g1),var(--g2));display:grid;place-items:center;font-size:26px;flex:none}
.li b{display:block;font-weight:640}
.li small{color:#8b92a1;font-size:12px}
.rm{border:0;background:none;color:#b0b6c2;cursor:pointer;font-size:13px;padding:6px}
.rm:hover{color:#d33}
.sum{background:#fff;border:1px solid #e8e9ee;border-radius:16px;padding:24px;height:fit-content}
.sum h3{margin:0 0 16px;font-size:16px}
.row{display:flex;justify-content:space-between;font-size:14px;color:#5b6270;margin-bottom:11px}
.row.tot{border-top:1px solid #eceef3;padding-top:14px;margin-top:6px;font-size:17px;color:#111318;font-weight:700}
.empty{text-align:center;padding:90px 0;color:#8b92a1}
.empty div{font-size:52px;margin-bottom:14px;opacity:.5}
.fields{display:grid;gap:14px;margin:0 0 20px}
label{font-size:12.5px;font-weight:650;color:#414855;display:block;margin-bottom:6px}
input.f,textarea.f{width:100%;height:44px;border:1px solid #e2e4ea;border-radius:10px;padding:0 13px;font-size:14px;font-family:inherit;outline:none;background:#fff;color:#111318}
textarea.f{height:78px;padding:11px 13px;resize:vertical}
input.f:focus,textarea.f:focus{border-color:#ff6b35;box-shadow:0 0 0 3px rgba(255,107,53,.12)}
.done{max-width:560px;margin:70px auto 90px;text-align:center}
.tick{width:76px;height:76px;border-radius:50%;background:#e8f8ef;color:#0f8a4d;display:grid;place-items:center;font-size:36px;margin:0 auto 22px}
.done h1{font-size:29px;letter-spacing:-.8px;margin:0 0 10px}
.done p{color:#6b7280;font-size:14.5px;line-height:1.6;margin:0 0 24px}
.orderbox{background:#fff;border:1px solid #e8e9ee;border-radius:16px;padding:22px;text-align:left;margin-bottom:26px}
footer{border-top:1px solid #e8e9ee;padding:28px 0 44px;color:#8b92a1;font-size:12.5px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:10px}
.dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:#0f8a4d;margin-right:6px}
.sickbar{background:#fff4ed;border:1px solid #ffd7c2;color:#8a3410;font-size:13px;padding:10px 14px;border-radius:10px;margin:16px 0 0;display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.sickbar b{font-weight:750}
.sickbar a{color:#c2410c;font-weight:650;text-decoration:underline}
.demo{max-width:780px;margin:44px auto 90px}
.demo .pill{display:inline-block;padding:6px 12px;border-radius:999px;background:#f2f3f6;font-size:11.5px;letter-spacing:.7px;text-transform:uppercase;font-weight:700;color:#5b6270}
.demo h1{font-size:36px;letter-spacing:-1.1px;margin:16px 0 12px;line-height:1.12}
.demo p.lead{color:#5b6270;font-size:15.5px;line-height:1.7;margin:0 0 28px;max-width:640px}
.meter{background:#fff;border:1px solid #e8e9ee;border-radius:16px;padding:22px 24px;margin:0 0 22px}
.meter .top{display:flex;justify-content:space-between;align-items:baseline;font-size:13.5px;color:#5b6270;margin-bottom:11px}
.meter .top b{color:#111318;font-size:16px;letter-spacing:-.3px}
.meter .hint{font-size:12.5px;color:#8b92a1;margin-top:10px}
.bar{height:15px;border-radius:8px;background:#eef0f4;overflow:hidden}
.bar i{display:block;height:100%;border-radius:8px;background:linear-gradient(90deg,#0f8a4d,#7bc96f);transition:width .4s ease}
.bar.hot i{background:linear-gradient(90deg,#ff6b35,#c81e1e)}
.demo .acts{display:flex;gap:12px;flex-wrap:wrap;align-items:center}
.demo .acts form{margin:0}
.demo .acts button{height:50px;border:0;border-radius:12px;font-size:15px;font-weight:680;cursor:pointer;padding:0 28px;font-family:inherit}
.break{background:#ff6b35;color:#fff}
.break:hover{background:#f25a22}
.fix{background:#fff;border:1px solid #e2e4ea!important;color:#111318}
.fix:hover{background:#f7f8fa}
.note{margin-top:26px;font-size:13px;color:#7a8191;line-height:1.65;max-width:620px}
.demo .status{display:inline-flex;align-items:center;gap:7px;font-size:13px;font-weight:600;margin-top:18px}
.demo .status .dot{width:8px;height:8px}
@media(max-width:820px){.two{grid-template-columns:1fr;gap:30px}.hero h1{font-size:29px}.hero{padding:30px 26px}.topbar{gap:12px}nav.links{display:none}}
"""

SEARCH_ICON = (
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#111318" '
    'stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>'
)


def page(title: str, body: str, count: int = 0, q: str = "") -> str:
    pct = mem_pct()
    if state["leak"]:
        banner = (
            '<div class="wrap"><div class="sickbar">'
            "<b>This shop is running out of memory.</b>"
            f"<span>Pages get slower as it fills up. Memory now {pct:.0f}%.</span>"
            '<a href="/demo">See the shop&rsquo;s health</a>'
            "</div></div>"
        )
        health = (
            f'<span style="color:#c2410c;font-weight:650">memory trouble &middot; '
            f"{pct:.0f}% used</span>"
        )
    else:
        banner = ""
        health = f'<span><span class="dot"></span>Service healthy &middot; uptime {int(time.time() - started)}s</span>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · ShopEasy</title>
<style>{CSS}</style></head><body>
<header class="top"><div class="wrap"><div class="topbar">
  <a class="brand" href="/"><span class="mark">S</span>ShopEasy</a>
  <form class="search" action="/search" method="get">
    {SEARCH_ICON}
    <input name="q" placeholder="Search kettles, lamps, desks…" value="{q}">
  </form>
  <nav class="links">
    <a href="/shop">All books</a>
    <a href="/category/Mystery">Mystery</a>
    <a href="/category/Romance">Romance</a>
    <a href="/track">Track order</a>
  </nav>
  <a class="cartbtn" href="/cart">Cart <span class="badge">{count}</span></a>
</div></div></header>
{banner}
{body}
<div class="wrap"><footer>
  {health}
  <span>memory {pct:.0f}% · {state['requests']} requests · <a href="/demo" style="color:#c2410c;font-weight:650">Demo controls</a></span>
</footer></div>
</body></html>"""


def art(p: dict, cls: str = "art") -> str:
    img = p.get("img")
    if img:
        return (
            f'<div class="{cls} pic">'
            f'<img src="/static/covers/{img}" alt="{html.escape(p["name"])}" loading="lazy">'
            f'<span class="sku">{p["sku"]}</span></div>'
        )
    return (
        f'<div class="{cls}" style="--g1:{p["g1"]};--g2:{p["g2"]}">'
        f'<span class="glyph">{p["glyph"]}</span>'
        f'<span class="sku">{p["sku"]}</span></div>'
    )


def stars(r: float) -> str:
    full = int(round(r))
    return "★" * full + "☆" * (5 - full)


def card(p: dict) -> str:
    off = round((1 - p["price"] / p["mrp"]) * 100)
    stock = "" if p["stock"] > 5 else f'<div class="stockline low">Only {p["stock"]} left</div>'
    return f"""<div class="card">
  <a href="/product/{p['id']}">{art(p)}
    <div class="off">-{off}%</div></a>
  <div class="body">
    <div class="cat">{p['cat']}</div>
    <a href="/product/{p['id']}"><div class="name">{p['name']}</div>
    <div class="tagl">{p['tagline']}</div></a>
    <div class="price"><b>{money(p['price'])}</b><s>{money(p['mrp'])}</s></div>
    <div class="rate"><span class="stars">{stars(p['rating'])}</span>{p['rating']} · {p['reviews']:,}</div>
    {stock}
    <form action="/cart/add" method="post">
      <input type="hidden" name="pid" value="{p['id']}">
      <button class="add" {'disabled' if p['stock'] == 0 else ''}>Add to cart</button>
    </form>
  </div>
</div>"""


def grid(items) -> str:
    if not items:
        return '<div class="empty"><div>🔍</div>No products matched. Try another search.</div>'
    return '<div class="grid">' + "".join(card(p) for p in items) + "</div>"


def chips(active: str) -> str:
    out = []
    for c in CATEGORIES:
        href = "/" if c == "All" else f"/category/{urllib.parse.quote(c)}"
        cls = "chip on" if c == active else "chip"
        out.append(f'<a class="{cls}" href="{href}">{c}</a>')
    return '<div class="chips">' + "".join(out) + "</div>"


# --------------------------------------------------------------------------- #
# storefront
# --------------------------------------------------------------------------- #
@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    t0 = enter()
    sid, sess, fresh = session_of(request)
    try:
        body = f"""<div class="wrap">
  <div class="hero">
    <span class="pill">New season · up to 30% off</span>
    <h1>Books worth keeping.</h1>
    <p>{len(CATALOG)} titles across {len(CATEGORIES) - 1} shelves, from mystery and romance
       to philosophy and travel. Free delivery over ₹1,499. 30-day returns, no questions.</p>
  </div>
  {chips('All')}
  <div class="sec"><h2>Featured this week</h2><span>{len(CATALOG)} titles in stock</span></div>
  {grid(CATALOG[:24])}
  <div style="padding-bottom:60px"><a class="chip" href="/shop">Browse all {len(CATALOG)} titles &rarr;</a></div>
</div>"""
        r = HTMLResponse(page("Shop", body, cart_count(sess)))
    finally:
        leave(t0)
    if fresh:
        r.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
    return r


@app.get("/shop", response_class=HTMLResponse)
def shop(request: Request, pg: int = 1):
    t0 = enter()
    sid, sess, fresh = session_of(request)
    try:
        per = 48
        pg = max(1, pg)
        total_pages = max(1, (len(CATALOG) + per - 1) // per)
        pg = min(pg, total_pages)
        start = (pg - 1) * per
        items = CATALOG[start : start + per]
        prev_link = (
            f'<a class="chip" href="/shop?pg={pg - 1}">&larr; Previous</a>'
            if pg > 1
            else ""
        )
        next_link = (
            f'<a class="chip" href="/shop?pg={pg + 1}">Next &rarr;</a>'
            if pg < total_pages
            else ""
        )
        body = f"""<div class="wrap">
  <div class="crumb"><a href="/">Shop</a> / All books</div>
  {chips('All')}
  <div class="sec"><h2>All books</h2><span>page {pg} of {total_pages} · {len(CATALOG)} titles</span></div>
  {grid(items)}
  <div style="display:flex;gap:10px;padding-bottom:60px">{prev_link}{next_link}</div>
</div>"""
        r = HTMLResponse(page("All books", body, cart_count(sess)))
    finally:
        leave(t0)
    if fresh:
        r.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
    return r


@app.get("/category/{cat}", response_class=HTMLResponse)
def category(cat: str, request: Request):
    t0 = enter()
    sid, sess, fresh = session_of(request)
    try:
        items = [p for p in CATALOG if p["cat"].lower() == cat.lower()]
        body = f"""<div class="wrap">
  <div class="crumb"><a href="/">Shop</a> / {cat}</div>
  {chips(cat)}
  <div class="sec"><h2>{cat}</h2><span>{len(items)} items</span></div>
  {grid(items)}
</div>"""
        r = HTMLResponse(page(cat, body, cart_count(sess)))
    finally:
        leave(t0)
    if fresh:
        r.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
    return r


@app.get("/search", response_class=HTMLResponse)
def search(request: Request, q: str = ""):
    t0 = enter()
    sid, sess, fresh = session_of(request)
    try:
        term = q.strip().lower()
        items = [
            p for p in CATALOG
            if not term or term in p["name"].lower() or term in p["tagline"].lower()
            or term in p["cat"].lower()
        ]
        body = f"""<div class="wrap">
  <div class="crumb"><a href="/">Shop</a> / Search</div>
  <div class="sec"><h2>{'“' + q + '”' if q else 'Everything in stock'}</h2>
    <span>{len(items)} result{'s' if len(items) != 1 else ''}</span></div>
  {grid(items)}
</div>"""
        r = HTMLResponse(page("Search", body, cart_count(sess), q))
    finally:
        leave(t0)
    if fresh:
        r.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
    return r


@app.get("/product/{pid}", response_class=HTMLResponse)
def product(pid: int, request: Request):
    t0 = enter()
    sid, sess, fresh = session_of(request)
    try:
        p = BY_ID.get(pid)
        if not p:
            raise HTTPException(status_code=404, detail="no such product")
        off = round((1 - p["price"] / p["mrp"]) * 100)
        stock_cls = "stockline" if p["stock"] > 5 else "stockline low"
        stock_txt = f"In stock · {p['stock']} available" if p["stock"] > 5 else f"Hurry — only {p['stock']} left"
        points = "".join(f"<li>{x}</li>" for x in p["points"])
        body = f"""<div class="wrap">
  <div class="two">
    <div>{art(p, 'bigart')}</div>
    <div>
      <div class="crumb"><a href="/">Shop</a> / <a href="/category/{p['cat']}">{p['cat']}</a> / {p['name']}</div>
      <div class="cat">{p['cat']}</div>
      <h1 class="pname">{p['name']}</h1>
      <p class="psub">{p['tagline']}</p>
      <div class="rate"><span class="stars">{stars(p['rating'])}</span> {p['rating']} · {p['reviews']:,} reviews</div>
      <div class="pprice" style="margin-top:14px"><b>{money(p['price'])}</b>
        <s>{money(p['mrp'])}</s><em>{off}% off</em></div>
      <div class="{stock_cls}">{stock_txt}</div>
      <ul class="points">{points}</ul>
      <form action="/cart/add" method="post">
        <input type="hidden" name="pid" value="{p['id']}">
        <div class="qty"><span style="padding-left:14px;font-size:13px;color:#5b6270">Qty</span>
          <select name="qty" style="height:42px;border:0;background:#fff;padding:0 12px;font-size:14px;font-weight:650;color:#111318;outline:none;cursor:pointer">
            <option>1</option><option>2</option><option>3</option><option>4</option><option>5</option>
          </select></div>
        <div class="buy">
          <button class="primary" {'disabled' if p['stock'] == 0 else ''}>Add to cart</button>
          <button class="ghost" formaction="/cart" formmethod="get">View cart</button>
        </div>
      </form>
      <div class="trust">
        <div><b>Free delivery</b>over ₹1,499</div>
        <div><b>30-day returns</b>no questions asked</div>
        <div><b>2-year warranty</b>on all hardware</div>
      </div>
    </div>
  </div>
</div>"""
        r = HTMLResponse(page(p["name"], body, cart_count(sess)))
    finally:
        leave(t0)
    if fresh:
        r.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
    return r


@app.get("/cart", response_class=HTMLResponse)
def cart(request: Request):
    t0 = enter()
    sid, sess, fresh = session_of(request)
    try:
        lines = cart_lines(sess)
        sub = cart_total(lines)
        ship = 0 if sub >= 1499 or sub == 0 else 79
        if not lines:
            inner = """<div class="empty"><div>🛒</div>
              <p>Your cart is empty.</p>
              <a class="chip" href="/">Browse the shop</a></div>"""
            body = f'<div class="wrap"><div class="sec" style="margin-top:34px"><h2>Cart</h2></div>{inner}</div>'
        else:
            rows = "".join(
                f"""<tr><td><div class="li">{art(l['p'], 'thumb')}
                  <div><b>{l['p']['name']}</b><small>{l['p']['sku']} · {l['p']['cat']}</small></div>
                </div></td>
                <td>{money(l['p']['price'])}</td>
                <td>× {l['qty']}</td>
                <td style="text-align:right">{money(l['total'])}</td>
                <td style="text-align:right">
                  <form action="/cart/remove" method="post">
                    <input type="hidden" name="pid" value="{l['p']['id']}">
                    <button class="rm">Remove</button>
                  </form>
                </td></tr>"""
                for l in lines
            )
            body = f"""<div class="wrap"><div class="sec" style="margin-top:34px">
  <h2>Your cart</h2><span>{cart_count(sess)} item{'s' if cart_count(sess) != 1 else ''}</span></div>
<div class="two" style="grid-template-columns:1.6fr .7fr;padding-top:0">
  <table class="tbl"><thead><tr><th>Item</th><th>Price</th><th>Qty</th>
    <th style="text-align:right">Total</th><th></th></tr></thead><tbody>{rows}</tbody></table>
  <div class="sum">
    <h3>Order summary</h3>
    <div class="row"><span>Subtotal</span><span>{money(sub)}</span></div>
    <div class="row"><span>Delivery</span><span>{'Free' if ship == 0 else money(ship)}</span></div>
    <div class="row tot"><span>Total</span><span>{money(sub + ship)}</span></div>
    <a href="/checkout"><button class="primary" style="width:100%;margin-top:18px">Checkout</button></a>
  </div>
</div></div>"""
        r = HTMLResponse(page("Cart", body, cart_count(sess)))
    finally:
        leave(t0)
    if fresh:
        r.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
    return r


@app.get("/checkout", response_class=HTMLResponse)
def checkout(request: Request):
    t0 = enter()
    sid, sess, fresh = session_of(request)
    try:
        lines = cart_lines(sess)
        sub = cart_total(lines)
        if not lines:
            r = RedirectResponse("/cart", status_code=303)
            return r
        ship = 0 if sub >= 1499 else 79
        body = f"""<div class="wrap"><div class="sec" style="margin-top:34px">
  <h2>Checkout</h2><span>Secure · demo store, no card charged</span></div>
<div class="two" style="grid-template-columns:1.3fr .8fr;padding-top:0">
  <form action="/checkout" method="post">
    <div class="fields">
      <div><label>Full name</label><input class="f" name="name" required value="Demo Shopper"></div>
      <div><label>Email</label><input class="f" name="email" type="email" required value="demo@shopeasy.dev"></div>
      <div><label>Delivery address</label><textarea class="f" name="address" required>12 MG Road, Bengaluru 560001</textarea></div>
      <div><label>Payment</label><input class="f" value="Cash on delivery (demo)" disabled></div>
    </div>
    <button class="primary" style="width:100%">Place order · {money(sub + ship)}</button>
  </form>
  <div class="sum">
    <h3>{cart_count(sess)} item{'s' if cart_count(sess) != 1 else ''}</h3>
    {"".join(f'<div class="row"><span>{l["p"]["name"]} × {l["qty"]}</span><span>{money(l["total"])}</span></div>' for l in lines)}
    <div class="row"><span>Delivery</span><span>{'Free' if ship == 0 else money(ship)}</span></div>
    <div class="row tot"><span>Total</span><span>{money(sub + ship)}</span></div>
  </div>
</div></div>"""
        r = HTMLResponse(page("Checkout", body, cart_count(sess)))
    finally:
        leave(t0)
    if fresh:
        r.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
    return r


async def form_body(request: Request) -> dict:
    raw = (await request.body()).decode("utf-8", "replace")
    return {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}


@app.post("/cart/add")
async def cart_add(request: Request):
    t0 = enter()
    try:
        f = await form_body(request)
        pid = int(f.get("pid", "0"))
        qty = max(1, min(9, int(f.get("qty", "1") or 1)))
        sid, sess, fresh = session_of(request)
        p = BY_ID.get(pid)
        if p:
            sess["cart"][pid] = min(9, sess["cart"].get(pid, 0) + qty)
            log(f"cart add: {p['name']} x{qty} (session {sid[:6]})")
        r = RedirectResponse("/cart", status_code=303)
    finally:
        leave(t0)
    if fresh:
        r.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
    return r


@app.post("/cart/remove")
async def cart_remove(request: Request):
    t0 = enter()
    try:
        f = await form_body(request)
        pid = int(f.get("pid", "0"))
        sid, sess, fresh = session_of(request)
        sess["cart"].pop(pid, None)
        r = RedirectResponse("/cart", status_code=303)
    finally:
        leave(t0)
    if fresh:
        r.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
    return r


@app.post("/checkout")
async def checkout_submit(request: Request):
    t0 = enter()
    try:
        f = await form_body(request)
        sid, sess, fresh = session_of(request)
        lines = cart_lines(sess)
        if not lines:
            return RedirectResponse("/cart", status_code=303)
        sub = cart_total(lines)
        ship = 0 if sub >= 1499 else 79
        oid = "SE-" + uuid.uuid4().hex[:6].upper()
        with orders_lock:
            save_order({
                "id": oid,
                "name": f.get("name", "Guest"),
                "email": f.get("email", ""),
                "address": f.get("address", ""),
                "items": [(l["p"]["name"], l["qty"], l["total"]) for l in lines],
                "total": sub + ship,
                "at": time.strftime("%d %b %Y, %H:%M"),
            })
        sess["cart"].clear()
        log(f"order placed: {oid} total={sub + ship}")
        r = RedirectResponse(f"/order/{oid}", status_code=303)
    finally:
        leave(t0)
    if fresh:
        r.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
    return r


@app.get("/order/{oid}", response_class=HTMLResponse)
def order(oid: str, request: Request):
    t0 = enter()
    sid, sess, fresh = session_of(request)
    try:
        with orders_lock:
            o = load_order(oid)
        if not o:
            raise HTTPException(status_code=404, detail="order not found")
        rows = "".join(
            f'<div class="row"><span>{n} × {q}</span><span>{money(t)}</span></div>'
            for n, q, t in o["items"]
        )
        body = f"""<div class="wrap"><div class="done">
  <div class="tick">✓</div>
  <h1>Order confirmed</h1>
  <p>Thanks {o['name']}. We emailed a receipt to {o['email']}.<br>
     Delivery in 3–5 working days.</p>
  <div class="orderbox">
    <div class="row"><span>Order</span><b>{o['id']}</b></div>
    <div class="row"><span>Placed</span><span>{o['at']}</span></div>
    {rows}
    <div class="row tot"><span>Total paid</span><span>{money(o['total'])}</span></div>
  </div>
  <a class="chip" href="/">Continue shopping</a>
</div></div>"""
        r = HTMLResponse(page("Order " + oid, body, cart_count(sess)))
    finally:
        leave(t0)
    if fresh:
        r.set_cookie("sid", sid, httponly=True, samesite="lax", max_age=86400)
    return r


@app.get("/track", response_class=HTMLResponse)
def track(oid: str = ""):
    oid = oid.strip().upper()
    if oid:
        o = load_order(oid)
        if o:
            return RedirectResponse(f"/order/{o['id']}", status_code=303)
        body = f"""<div class="wrap"><div class="done">
  <h1>Order not found</h1>
  <p>We could not find <b>{html.escape(oid)}</b>. Check the ID in your confirmation email
     (it looks like <b>SE-1A2B3C</b>) and try again.</p>
  <a class="chip" href="/track">Try another ID</a>
</div></div>"""
        return HTMLResponse(page("Track order", body))
    body = """<div class="wrap"><div class="done">
  <h1>Track your order</h1>
  <p>Enter the order ID from your confirmation email.</p>
  <form method="get" action="/track" style="display:flex;gap:10px;margin:22px 0 8px">
    <input name="oid" placeholder="SE-1A2B3C" style="flex:1;padding:14px 16px;border:1px solid #e2e4ea;border-radius:12px;font-size:15px"
      autocapitalize="characters">
    <button class="chip" type="submit" style="border:none;cursor:pointer;background:#111318;color:#fff">Track</button>
  </form>
</div></div>"""
    return HTMLResponse(page("Track order", body))


# --------------------------------------------------------------------------- #
# ops surface — this is what Sentinel watches
# --------------------------------------------------------------------------- #
@app.get("/health")
def health():
    p = mem_pct()
    status = "ok" if p < 85 else "degraded"
    return {"status": status, "uptime_s": round(time.time() - started, 1), "mem_pct": round(p, 1)}


@app.get("/api/products")
def api_products():
    t0 = enter()
    try:
        items = [
            {"id": p["id"], "name": p["name"], "price": p["price"],
             "category": p["cat"], "stock": p["stock"], "rating": p["rating"]}
            for p in CATALOG
        ]
        return {"items": items, "count": len(items),
                "served_in_ms": round((time.perf_counter() - t0) * 1000, 1)}
    except Exception:
        state["errors"] += 1
        raise
    finally:
        leave(t0)


@app.get("/metrics")
def metrics():
    lat = list(state["latencies"])
    avg_lat = sum(lat) / len(lat) if lat else 0.0
    p = mem_pct()
    if p >= 85:
        log(f"WARN memory critical: {p:.0f}% rss={rss_mb():.0f}MB")
    return {
        "cpu_pct": psutil.cpu_percent(interval=None),
        "mem_mb": round(rss_mb(), 1),
        "mem_pct": round(p, 1),
        "latency_ms": round(avg_lat, 1),
        "latency_max_ms": round(max(lat), 1) if lat else 0.0,
        "requests": state["requests"],
        "errors": state["errors"],
        "uptime_s": round(time.time() - started, 1),
        "leak_active": state["leak"],
        "slow_ms": state["slow_ms"],
        "error_rate": state["error_rate"],
        "mem_limit_mb": MEM_LIMIT_MB,
        "orders": order_count(),
        "disk_pct": round(disk_pct(), 1),
        "net_mbps": round(net_mbps(), 3),
    }


@app.get("/logs")
def get_logs():
    return {"lines": list(logs)[-120:]}


@app.post("/admin/leak")
def start_leak(x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    if not state["leak"]:
        state["leak"] = True
        log(f"FAULT INJECTED: memory leak started at {LEAK_RATE_MB}MB/{LEAK_INTERVAL_S}s")
    return {"leak": True, "rate_mb": LEAK_RATE_MB}


@app.post("/admin/reset")
def reset(x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    state["leak"] = False
    state["slow_ms"] = 0.0
    state["error_rate"] = 0.0
    state["errors"] = 0
    n = len(state["chunks"])
    state["chunks"].clear()
    state["latencies"].clear()  # drop slow samples taken during the fault, or the
    #                            post-recovery average keeps reporting the old damage
    gc.collect()
    log(f"RECOVERY: all faults cleared, {n} chunks freed, rss={rss_mb():.0f}MB")
    return {
        "leak": False,
        "slow_ms": 0.0,
        "error_rate": 0.0,
        "freed_chunks": n,
        "mem_pct": round(mem_pct(), 1),
    }


# --------------------------------------------------------------------------- #
# storefront demo controls - the fault starts here, on the shop's own page
# --------------------------------------------------------------------------- #
def demo_page() -> str:
    pct = mem_pct()
    hot = pct >= 70
    leak = state["leak"]
    slow = state["slow_ms"]
    errs = state["error_rate"]

    def dot(on: bool, on_color: str, text: str) -> str:
        color = on_color if on else "#0f8a4d"
        return (
            f'<span class="status" style="color:{color}">'
            f'<span class="dot" style="background:{color}"></span>{text}</span>'
        )

    status = "".join(
        [
            dot(
                leak,
                "#c2410c",
                "Memory leaking right now - every page gets slower as it fills"
                if leak
                else "Memory is stable - no leak running",
            ),
            dot(
                slow > 0,
                "#b45309",
                f"Every request is delayed by {slow:.0f}ms right now"
                if slow > 0
                else "Response times are normal",
            ),
            dot(
                errs > 0,
                "#b91c1c",
                f"{errs * 100:.0f}% of customer requests are failing with a real 500"
                if errs > 0
                else "No requests are failing",
            ),
        ]
    )
    body = f"""<div class="wrap"><div class="demo">
  <span class="pill">Store demo</span>
  <h1>Break this shop, watch Sentinel fix it.</h1>
  <p class="lead">This is a real storefront, not a mock-up. Press the button and the shop really
  starts leaking memory: it keeps taking memory and never gives it back, and every page gets slower
  as it fills. Sentinel watches this shop every two seconds from outside, spots the climb, reads the
  shop&rsquo;s own logs to work out why, asks a person before touching anything, then fixes it and
  proves the fix with fresh numbers.</p>
  <div class="meter">
    <div class="top"><span>Memory this shop is using right now</span><b id="memval">{pct:.0f}%</b></div>
    <div class="bar{' hot' if hot else ''}" id="membar"><i id="memfill" style="width:{min(100, max(2, pct)):.0f}%"></i></div>
    <div class="hint" id="memhint">The shop gets slow above 55%. Sentinel raises the alarm at 75%.</div>
  </div>
  <div class="acts">
    <form method="post" action="/demo/leak"><button class="break" type="submit">Start a memory leak</button></form>
    <form method="post" action="/demo/slow"><button class="break" type="submit">Make every page slow</button></form>
    <form method="post" action="/demo/errors"><button class="break" type="submit">Break half the requests</button></form>
    <form method="post" action="/demo/reset"><button class="fix" type="submit">Fix everything</button></form>
  </div>
  {status}
  <p class="note">Three real faults, one at a time or all together. Nothing on this page talks to the
  dashboard. The shop gets sick on its own, and the dashboard finds out by watching it. Keep this tab
  open next to Sentinel to see the alert appear without anyone clicking anything on the monitoring side.</p>
</div></div>
<script>
(function () {{
  var buf = [], val = document.getElementById('memval'), fill = document.getElementById('memfill'),
      bar = document.getElementById('membar'), hint = document.getElementById('memhint');
  if (!val) return;
  function slope() {{
    if (buf.length < 3) return null;
    var t0 = buf[0][0], n = buf.length, sx = 0, sy = 0, sxx = 0, sxy = 0;
    for (var i = 0; i < n; i++) {{
      var x = (buf[i][0] - t0) / 1000, y = buf[i][1];
      sx += x; sy += y; sxx += x * x; sxy += x * y;
    }}
    var d = n * sxx - sx * sx;
    if (Math.abs(d) < 1e-6) return null;
    var m = (n * sxy - sx * sy) / d;
    return m > 0.02 ? m : null;
  }}
  function tick() {{
    fetch('/metrics', {{ cache: 'no-store' }}).then(function (r) {{ return r.json(); }}).then(function (m) {{
      var p = Math.round(m.mem_pct);
      buf.push([Date.now(), p]); if (buf.length > 10) buf.shift();
      val.textContent = p + '%';
      fill.style.width = Math.min(100, Math.max(2, p)) + '%';
      bar.className = 'bar' + (p >= 70 ? ' hot' : '');
      var s = slope();
      if (m.leak_active && s) {{
        var eta = Math.max(0, Math.round((100 - p) / s));
        hint.textContent = 'Leaking. At this speed memory hits 100% in about ' + eta + ' seconds.';
      }} else if (m.leak_active) {{
        hint.textContent = 'Leaking. Memory is climbing.';
      }} else {{
        hint.textContent = 'The shop gets slow above 55%. Sentinel raises the alarm at 75%.';
      }}
    }}).catch(function () {{}});
  }}
  setInterval(tick, 1500);
}})();
</script>"""
    return page("Store demo", body)


def demo_guard() -> None:
    if not DEMO_PANEL:
        raise HTTPException(status_code=404, detail="demo panel disabled")


@app.get("/demo", response_class=HTMLResponse)
def demo(request: Request):
    demo_guard()
    t0 = enter()
    r = HTMLResponse(demo_page())
    leave(t0)
    return r


@app.post("/demo/leak")
def demo_leak():
    demo_guard()
    if not state["leak"]:
        state["leak"] = True
        log(
            f"FAULT INJECTED from the storefront: memory leak started at "
            f"{LEAK_RATE_MB}MB/{LEAK_INTERVAL_S}s"
        )
    return RedirectResponse("/demo", status_code=303)


@app.post("/demo/slow")
def demo_slow():
    demo_guard()
    state["slow_ms"] = 1500.0
    log("FAULT INJECTED from the storefront: 1500ms delay added to every request")
    return RedirectResponse("/demo", status_code=303)


@app.post("/demo/errors")
def demo_errors():
    demo_guard()
    state["error_rate"] = 0.5
    log("FAULT INJECTED from the storefront: 50% of requests will fail with 500")
    return RedirectResponse("/demo", status_code=303)


@app.post("/demo/reset")
def demo_reset():
    demo_guard()
    state["leak"] = False
    state["slow_ms"] = 0.0
    state["error_rate"] = 0.0
    state["errors"] = 0
    n = len(state["chunks"])
    state["chunks"].clear()
    state["latencies"].clear()
    gc.collect()
    log(f"RECOVERY from the storefront: all faults cleared, {n} chunks freed, rss={rss_mb():.0f}MB")
    return RedirectResponse("/demo", status_code=303)
