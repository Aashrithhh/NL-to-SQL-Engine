# End-to-end module routing & isolation tests (Playwright)

These Playwright tests drive the **live SPA** in a real browser and verify the
three-module analytics architecture (P2P / T&E / O2C) end to end against the
**live backend and database**.

For every question the suite:
1. selects a module in the UI (or `Auto-route`),
2. sends the question through the real chat UI,
3. captures the `/api/chat` response (which includes the generated SQL because
   the dev backend runs with `EXPOSE_SQL=true`),
4. asserts **routing** (the SQL's tables map to the expected module) and
   **cross-module isolation** (the SQL references *only* that module's tables —
   no other module's tables or columns leak in),
5. writes every captured case to `e2e/.artifacts/results.json`.

A companion Python verifier then **re-executes the captured SQL against the live
ProjectDB** to confirm database accuracy (answer figures grounded in real rows;
O2C tables return 0 rows by design).

## Prerequisites (live stack must be running)

- Frontend dev server: `npm run dev` (http://localhost:5173)
- Backend: `..\env\Scripts\python.exe -m uvicorn app.main:app --port 8000` with
  **`EXPOSE_SQL=true`** and `CHAT_CLIENT_JWT` set in `backend/.env`
  (the suite needs the generated SQL and the SPA chat token).
- A reachable database (locally: `FORCE_LOCAL_DB=true` → `.\SQL2025\ProjectDB`).
- Azure OpenAI / OpenAI configured (the pipeline makes real LLM calls).

## Run

```powershell
# 1. UI suite (real browser, real LLM, real DB) — writes e2e/.artifacts/results.json
cd frontend
npm run e2e
npm run e2e:report        # open the HTML report

# 2. DB-accuracy verifier — re-runs the captured SQL against the live DB
cd ..\backend
..\env\Scripts\python.exe scripts\e2e_verify_db.py
```

## Notes

- Tests run **serially** (`workers: 1`) with generous timeouts because each
  question is a real LLM round-trip (~40s–2m).
- The canonical table→module map lives in `e2e/helpers.ts` and mirrors the
  backend schema package (`schema_p2p` / `schema_te` / `schema_o2c`). Keep it in
  sync if the schema modules change.
- **O2C tables are empty by design**, so O2C cases assert valid routing /
  isolation / execution and **0 rows** — accuracy of nonexistent data is not
  claimed.
- **P2P amount queries** are expected to fail at execution on the *local*
  ProjectDB: the P2P allowlist targets the production schema, whose amount
  columns (e.g. `AmountExcl_OC`) were renamed in the local DB. Routing and
  isolation still hold; this is pre-existing environment drift, unrelated to the
  module architecture. COUNT-style P2P queries execute fine.
