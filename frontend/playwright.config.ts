import { defineConfig } from "@playwright/test";
import type { PlaywrightTestConfig } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";
import { testAdmin } from "./e2e/fixtures";

const frontend = fileURLToPath(new URL(".", import.meta.url));
const backend = fileURLToPath(new URL("../backend/", import.meta.url));
const cache = join(frontend, "node_modules", ".cache");
mkdirSync(cache, { recursive: true });
const databasePrefix = "playwright-" + randomUUID();
const demoOrigin = "http://127.0.0.1:18881";
const protectedOrigin = "http://127.0.0.1:18883";

type WebServer = Exclude<NonNullable<PlaywrightTestConfig["webServer"]>, unknown[]>;

function servers(apiPort: number, appPort: number, origin: string, protectedMode: boolean): WebServer[] {
  const apiOrigin = `http://127.0.0.1:${apiPort}`;
  const database = (kind: string) => "sqlite:///" + join(cache, `${databasePrefix}-${apiPort}-${kind}.sqlite3`).replaceAll("\\", "/");
  return [
    {
      cwd: backend,
      command: `uv run --no-sync python -m uvicorn app.main:app --host 127.0.0.1 --port ${apiPort} --no-access-log`,
      url: `${apiOrigin}/api/health`,
      timeout: 60_000,
      env: {
        UV_CACHE_DIR: join(cache, "uv-playwright"),
        APP_ENV: "test",
        LLM_PROVIDER: "fake",
        DATABASE_URL: database("analytics"),
        ANALYTICS_DATABASE_URL: database("analytics"),
        IDENTITY_DATABASE_URL: database("identity"),
        BLOCKED_NAMES_CSV: "",
        CONSENT_FILE: "",
        CRISIS_CONTACTS: "",
        REDIS_URL: "",
        // Как при локальном запуске, демо проверяет Origin относительно заголовка Host.
        PUBLIC_ORIGIN: protectedMode ? origin : "",
        ADMIN_USERNAME: testAdmin.username,
        ADMIN_PASSWORD: protectedMode ? testAdmin.password : "",
      },
    },
    {
      cwd: frontend,
      command: (protectedMode ? "" : "npm run build && ")
        + `npm run preview -- --host 127.0.0.1 --port ${appPort} --strictPort`,
      url: origin,
      timeout: 60_000,
      env: { API_TARGET: apiOrigin },
    },
  ];
}

const desktop = { width: 1280, height: 900 };

export default defineConfig({
  testDir: "./e2e",
  outputDir: "./node_modules/.cache/playwright-results",
  timeout: 45_000,
  workers: 1,
  use: {
    browserName: "chromium",
    acceptDownloads: true,
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
    launchOptions: { executablePath: process.env.PLAYWRIGHT_EXECUTABLE_PATH || undefined },
  },
  projects: [
    { name: "demo-desktop", testMatch: "demo.spec.ts", use: { baseURL: demoOrigin, viewport: desktop } },
    {
      name: "demo-mobile",
      testMatch: "demo.spec.ts",
      use: { baseURL: demoOrigin, viewport: { width: 360, height: 800 }, isMobile: true, hasTouch: true },
    },
    { name: "protected-desktop", testMatch: "protected.spec.ts", use: { baseURL: protectedOrigin, viewport: desktop } },
  ],
  webServer: [...servers(18880, 18881, demoOrigin, false), ...servers(18882, 18883, protectedOrigin, true)],
});
