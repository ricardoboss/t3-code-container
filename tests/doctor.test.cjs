const assert = require("node:assert/strict");
const { spawnSync } = require("node:child_process");
const { test } = require("node:test");

test("check-tools --doctor reports healthy browser CDP, terminfo, and IPv4 precedence offline", () => {
  const result = spawnSync("/usr/local/bin/check-tools", ["--doctor", "--json"], {
    encoding: "utf8",
    timeout: 60_000,
  });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  const report = JSON.parse(result.stdout);
  assert.equal(report["browser.cdp-click"]?.status, "ok", JSON.stringify(report["browser.cdp-click"]));
  assert.equal(report["network.ipv4-precedence"]?.status, "ok", JSON.stringify(report["network.ipv4-precedence"]));
  assert.equal(report["terminal.terminfo"]?.status, "ok", JSON.stringify(report["terminal.terminfo"]));
  for (const [name, entry] of Object.entries(report)) {
    assert.notEqual(entry.status, "FAIL", `${name}: ${entry.detail}`);
  }
});
