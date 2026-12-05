"""ShopEasy victim service — a real web app that can really get sick.

Metrics are real (psutil), the memory leak is real (bytearrays appended on a
thread), degradation is real (request handler sleeps longer as memory fills).
Nothing here is animated for the camera.

Run:  uvicorn app:app --port 8080
Fault:  curl -X POST "http://localhost:8080/admin/leak" -H "X-Admin-Token: demo-token"
Fix:    curl -X POST "http://localhost:8080/admin/reset" -H "X-Admin-Token: demo-token"
"""
import collections
import gc
import os
import random
import threading
import time
import urllib.request

import psutil
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse

app = FastAPI(title="ShopEasy")

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "demo-token")
MEM_LIMIT_MB = float(os.getenv("MEM_LIMIT_MB", "512"))
LEAK_RATE_MB = float(os.getenv("LEAK_RATE_MB", "1"))
LEAK_INTERVAL_S = 0.5
DEMO_TRAFFIC = os.getenv("DEMO_TRAFFIC", "1") == "1"

started = time.time()
state = {
    "leak": False,
    "chunks": [],
    "requests": 0,
    "errors": 0,
    "latencies": collections.deque(maxlen=60),
}
logs = collections.deque(maxlen=400)


def log(msg: str) -> None:
    logs.append(f"{time.strftime('%H:%M:%S')} {msg}")


def rss_mb() -> float:
    return psutil.Process().memory_info().rss / (1024 * 1024)


def mem_pct() -> float:
    return min(100.0, rss_mb() / MEM_LIMIT_MB * 100.0)


def degradation_delay() -> float:
    p = mem_pct()
    if p < 55:
        return 0.0
    return min(3.0, (p - 55) / 45.0 * 3.0)


def leak_loop() -> None:
    while True:
        if state["leak"]:
            state["chunks"].append(bytearray(int(LEAK_RATE_MB * 1024 * 1024)))
            if len(state["chunks"]) % 20 == 0:
                log(f"heap growth: {len(state['chunks'])} chunks, rss={rss_mb():.0f}MB")
        time.sleep(LEAK_INTERVAL_S)


def traffic_loop() -> None:
    # keeps latency numbers real and the free-tier instance warm
    time.sleep(3)
    while True:
        try:
            urllib.request.urlopen("http://127.0.0.1:" + os.getenv("PORT", "8080") + "/api/products", timeout=10)
        except Exception:
            pass
        time.sleep(1.5)


threading.Thread(target=leak_loop, daemon=True).start()
if DEMO_TRAFFIC:
    threading.Thread(target=traffic_loop, daemon=True).start()
log("ShopEasy started")


def require_admin(token: str | None) -> None:
    if token != ADMIN_TOKEN:
        raise HTTPException(status_code=403, detail="bad admin token")


@app.get("/", response_class=HTMLResponse)
def home():
    products = [
        ("Aero Kettle", "1.7L stainless, 5-min boil", 2499),
        ("Loop Chair", "oak frame, linen seat", 8999),
        ("Nimbus Lamp", "warm dimmable, touch base", 3299),
        ("Field Notebook", "A5, 120gsm, dot grid", 499),
    ]
    cards = "".join(
        f'<div class="card"><h3>{n}</h3><p>{d}</p><span>Rs {p}</span></div>' for n, d, p in products
    )
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>ShopEasy</title>
<style>
body{{background:#0d1117;color:#e6edf3;font-family:system-ui,sans-serif;margin:0;padding:40px}}
h1{{font-weight:600}} .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px;margin-top:24px}}
.card{{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:18px}}
.card h3{{margin:0 0 6px}} .card p{{color:#8b949e;margin:0 0 12px;font-size:14px}}
.card span{{color:#3fb950;font-weight:600}} footer{{margin-top:32px;color:#8b949e;font-size:13px}}
</style></head><body>
<h1>ShopEasy</h1><p style="color:#8b949e">Small store, real servers.</p>
<div class="grid">{cards}</div>
<footer>uptime {int(time.time()-started)}s · memory {mem_pct():.0f}%</footer>
</body></html>"""


@app.get("/health")
def health():
    p = mem_pct()
    status = "ok" if p < 85 else "degraded"
    return {"status": status, "uptime_s": round(time.time() - started, 1), "mem_pct": round(p, 1)}


@app.get("/api/products")
def products():
    t0 = time.perf_counter()
    state["requests"] += 1
    try:
        time.sleep(degradation_delay() + random.uniform(0, 0.05))
        items = [
            {"id": 1, "name": "Aero Kettle", "price": 2499},
            {"id": 2, "name": "Loop Chair", "price": 8999},
            {"id": 3, "name": "Nimbus Lamp", "price": 3299},
            {"id": 4, "name": "Field Notebook", "price": 499},
        ]
        return {"items": items, "served_in_ms": round((time.perf_counter() - t0) * 1000, 1)}
    except Exception:
        state["errors"] += 1
        raise
    finally:
        state["latencies"].append((time.perf_counter() - t0) * 1000)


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
        "mem_limit_mb": MEM_LIMIT_MB,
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
    n = len(state["chunks"])
    state["chunks"].clear()
    state["latencies"].clear()  # drop slow samples taken during the fault, or the
    #                            post-recovery average keeps reporting the old damage
    gc.collect()
    log(f"RECOVERY: leak stopped, {n} chunks freed, rss={rss_mb():.0f}MB")
    return {"leak": False, "freed_chunks": n, "mem_pct": round(mem_pct(), 1)}
