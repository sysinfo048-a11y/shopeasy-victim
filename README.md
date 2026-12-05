# ShopEasy — victim service

Real web app, real memory, real degradation. Deploy this FIRST, before Sentinel.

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

Watch memory climb at `/metrics`. Reset:

```powershell
curl.exe -X POST "http://localhost:8080/admin/reset" -H "X-Admin-Token: demo-token"
```

## Render deploy (free)

1. Push this folder as its own GitHub repo.
2. Render → New → Blueprint → pick the repo → it reads `render.yaml`.
3. Set `ADMIN_TOKEN` to a value you choose. Copy that same value into Sentinel's
   `VICTIM_ADMIN_TOKEN`.
4. Note the service ID from the Render dashboard URL (`srv-...`). Sentinel needs it
   for `RENDER_SERVICE_ID`.

Free tier sleeps after inactivity. Hit `/health` once before the demo, and the
built-in demo traffic (every 1.5s) keeps it warm while running.
