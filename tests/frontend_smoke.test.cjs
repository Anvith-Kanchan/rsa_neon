const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const root = path.resolve(__dirname, "..");
const html = fs.readFileSync(path.join(root, "app/frontend/index.html"), "utf8");
const js = fs.readFileSync(path.join(root, "app/frontend/app.js"), "utf8");

test("analytics navigation is connected to a real workspace and API loader", () => {
  assert.match(html, /data-tab="analytics"/);
  assert.match(html, /id="view-analytics"/);
  assert.match(js, /function loadAnalytics\(/);
  assert.match(js, /\/api\/v1\/analytics\/demand\/trends/);
  assert.match(js, /\/api\/v1\/analytics\/forecast/);
  assert.match(js, /\/api\/v1\/analytics\/coverage/);
});

test("incident explorer exposes source detail and deterministic comparison actions", () => {
  assert.match(html, /id="incident-detail"/);
  assert.match(html, /id="incident-comparison"/);
  assert.match(js, /function openIntelligenceSource\(/);
  assert.match(js, /function compareSelectedIncidents\(/);
  assert.match(js, /\/api\/v1\/intelligence\/compare/);
  assert.match(js, /\/api\/v1\/intelligence\/sources/);
});

test("assistant retains session history and displays citation source actions", () => {
  assert.match(js, /assistantHistory: \[\]/);
  assert.match(js, /function renderAssistantHistory\(/);
  assert.match(js, /data-open-source-type/);
});

test("SSE client handles replay gaps and bounded exponential reconnects", () => {
  assert.match(js, /eventType === "replay_gap"/);
  assert.match(js, /oldest_available_id/);
  assert.match(js, /Math\.min\(30000, 1000 \* \(2 \*\* Math\.min\(reconnectAttempt, 5\)\)\)/);
});

test("all primary workspaces have matching navigation targets", () => {
  for (const name of ["customer", "dispatcher", "intelligence", "analytics"]) {
    assert.match(html, new RegExp(`data-tab="${name}"`));
    assert.match(html, new RegExp(`id="view-${name}"`));
  }
});

test("authenticated session gate hides workspaces until a capability session is loaded", () => {
  assert.match(html, /id="auth-gate"/);
  assert.match(html, /id="workspace-tabs"[^>]*hidden/);
  assert.match(html, /id="btn-disconnect"/);
  assert.match(js, /function refreshSession\(/);
  assert.match(js, /function applyWorkspaceAccess\(/);
  assert.match(js, /state\.principal\.workspaces/);
  assert.match(js, /sessionStorage\.removeItem\("rsa_access_token"\)/);
});

test("browser requests do not persist credentials or follow API redirects", () => {
  assert.match(js, /credentials: "same-origin"/);
  assert.match(js, /cache: "no-store"/);
  assert.match(js, /redirect: "error"/);
  assert.doesNotMatch(js, /localStorage\.setItem\(["']rsa_access_token/);
});

test("customer-facing landing page uses the new premium responsive visual system", () => {
  assert.match(html, /Every journey deserves/);
  assert.match(html, /hero-services/);
  const css = fs.readFileSync(path.join(root, "app/frontend/styles.css"), "utf8");
  assert.match(css, /prefers-reduced-motion/);
  assert.match(css, /@media \(max-width:760px\)/);
  assert.match(css, /--bg: #f3f0e8/);
});

test("production editorial visual system keeps local media, warm palette and accessible controls", () => {
  const css = fs.readFileSync(path.join(root, "app/frontend/styles.css"), "utf8");
  assert.match(css, /--bg: #f3f0e8/);
  assert.match(css, /--accent: #b68a4a/);
  assert.match(css, /:focus-visible/);
  assert.match(css, /prefers-reduced-motion/);
  assert.match(css, /@media \(max-width:760px\)/);
  const panorama = fs.readFileSync(path.join(root, "app/frontend/roadside-panorama.svg"), "utf8");
  assert.match(panorama, /<svg/);
  assert.match(css, /roadside-panorama\.svg/);
});


test("workspace navigation follows the compact floating capsule reference", () => {
  assert.match(html, /workspace-nav-label/);
  assert.match(html, /tab-icon/);
  for (const name of ["customer", "dispatcher", "intelligence", "analytics"]) {
    assert.match(html, new RegExp(`data-tab="${name}"`));
  }
  const css = fs.readFileSync(path.join(root, "app/frontend/styles.css"), "utf8");
  assert.match(css, /border-radius: 999px/);
  assert.match(css, /backdrop-filter: blur\\(16px\\)/);
  assert.match(css, /workspace-tabs \\.tab-btn\\.active/);
  assert.match(css, /@media \\(max-width: 760px\\)/);
});
