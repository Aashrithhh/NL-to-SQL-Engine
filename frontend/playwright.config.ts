import { defineConfig, devices } from '@playwright/test'

/**
 * Playwright E2E config for the Vendor Analytics chat SPA.
 *
 * These tests run against the ALREADY-RUNNING live stack:
 *   - frontend (Vite dev) on http://localhost:5173
 *   - backend (FastAPI/uvicorn) on http://localhost:8000  (proxied via /api)
 *   - the live SQL Server 2025 ProjectDB (FORCE_LOCAL_DB=true)
 *
 * The backend must have EXPOSE_SQL=true so the /api/chat response carries the
 * generated SQL — the suite asserts module routing and cross-module isolation
 * from the actual tables the generator used.
 *
 * Each test issues REAL LLM calls, so timeouts are generous and tests run
 * serially (workers=1) to avoid hammering the model / sharing chat state.
 */
export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  // LLM generation (+ optional retry round) can take a while.
  timeout: 180_000,
  expect: { timeout: 15_000 },
  reporter: [['list'], ['html', { open: 'never', outputFolder: 'e2e/.report' }]],
  use: {
    baseURL: 'http://localhost:5173',
    trace: 'retain-on-failure',
    actionTimeout: 30_000,
  },
  projects: [
    { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
  ],
})
