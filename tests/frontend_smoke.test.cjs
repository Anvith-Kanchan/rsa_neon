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
