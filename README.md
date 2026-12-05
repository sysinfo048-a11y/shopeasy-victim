# ShopEasy — victim service

A real storefront that can really get sick. 12 products, product pages, search,
categories, cart, checkout, order confirmation — plus real metrics and a real
memory leak. Deploy this FIRST, before Sentinel.

## Pages

| route | what it is |
|---|---|
| `/` | storefront home, hero + full catalog |
| `/category/{cat}` | Kitchen, Furniture, Lighting, Stationery, Home |
| `/search?q=` | search across name, tagline, category |
| `/product/{id}` | product detail, qty, add to cart |
| `/cart` | line items, subtotal, delivery, total |
| `/checkout` | address form → order |
| `/order/{id}` | order confirmation |

Cart state is server-side per session (cookie `sid`), so the loop survives
redirects exactly like a real shop.

## Ops surface — this is what Sentinel watches

| route | returns |
|---|---|
| `/health` | `status`, `uptime_s`, `mem_pct` |
| `/metrics` | cpu, mem, latency avg/max, requests, errors, leak flag |
| `/logs` | last 120 log lines |
| `/api/products` | JSON catalog (used by the built-in traffic loop) |

## Local

```powershell
cd projects\sentinel\victim
..\..\..\.venv\Scripts\python -m pip install -r requirements.txt
..\..\..\.venv\Scripts\python -m uvicorn app:app --port 8080
```

- Site: http://localhost:8080
- Health: http://localhost:8080/health
- Metrics: http://localhost:8080/metrics

Inject the fault:

```powershell
curl.exe -X POST "http://localhost:8080/admin/leak" -H "X-Admin-Token: demo-token"
```

Watch memory climb at `/metrics`, and the shop itself get slower. Reset:

```powershell
curl.exe -X POST "http://localhost:8080/admin/reset" -H "X-Admin-Token: demo-token"
```

## How the sickness is real

- `leak_loop` appends `LEAK_RATE_MB` bytearrays every 0.5s while `leak` is true —
  actual RSS growth, visible in `psutil`.
- `degradation_delay()` adds up to 3s of sleep per request once memory passes
  55%, so **every page** (not just an API) slows down as the process fills.
- `/metrics` latency is measured from real request timings in a rolling window.
- `/admin/reset` clears the chunks, runs `gc.collect()`, and clears the latency
  window so post-recovery numbers are not polluted by fault-time samples.

## Render deploy (free)

1. Push this folder as its own GitHub repo.
2. Render → New → Blueprint → pick the repo → it reads `render.yaml`.
3. Set `ADMIN_TOKEN` to a value you choose. Copy that same value into Sentinel's
   `VICTIM_ADMIN_TOKEN`.
4. Note the service ID from the Render dashboard URL (`srv-...`). Sentinel needs it
   for `RENDER_SERVICE_ID`.

Free tier sleeps after inactivity. Hit `/health` once before the demo, and the
built-in demo traffic (every 1.5s) keeps it warm while running.
