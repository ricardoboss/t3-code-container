// Run inside the built image: node --test /tests/t3-entrypoint.test.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawn, spawnSync } = require("node:child_process");
const { test } = require("node:test");

test("seeds an existing home without changing user data, then follows the updated service runtime", (t) => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "t3-entrypoint-"));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  fs.writeFileSync(path.join(home, "user-data"), "keep me");
  const settingsPath = path.join(home, "userdata/settings.json");
  fs.mkdirSync(path.dirname(settingsPath));
  fs.writeFileSync(settingsPath, JSON.stringify({ backgroundActivityProfile: "performance" }));
  const run = (...args) => {
    const result = spawnSync("/usr/local/bin/t3", args, {
      env: { ...process.env, T3CODE_HOME: home },
      encoding: "utf8",
      timeout: 30000,
    });
    assert.equal(result.status, 0, result.stderr);
    return result.stdout.trim();
  };

  const initial = fs.readFileSync("/opt/t3/version", "utf8").trim();
  assert.ok(run("--version").endsWith(`v${initial}`));
  assert.deepEqual(JSON.parse(fs.readFileSync(settingsPath)), {
    backgroundActivityProfile: "performance",
    keepAwakeWhileAgentsWork: false,
  });
  assert.equal(fs.readFileSync(path.join(home, "user-data"), "utf8"), "keep me");
  const statePath = path.join(home, "runtime/service-state.json");
  assert.deepEqual(JSON.parse(fs.readFileSync(statePath)), { protocol: 3, activeVersion: initial });
  assert.deepEqual(fs.readdirSync(path.join(home, "runtime/versions")), [initial]);
  const browserVersion = fs.readFileSync("/opt/t3-browser/version", "utf8").trim();
  const browser = path.join(home, "tools/chrome-headless-shell/linux64", browserVersion, "chrome-headless-shell");
  assert.ok(fs.statSync(browser).mode & 0o111);

  const updated = "99.0.0";
  const versionDir = path.join(home, "runtime/versions", updated);
  fs.mkdirSync(versionDir);
  fs.writeFileSync(path.join(versionDir, ".install-complete"), updated);
  fs.writeFileSync(
    path.join(versionDir, "t3"),
    "#!/usr/bin/env node\nconsole.log(JSON.stringify(process.argv.slice(2)));\n",
    { mode: 0o755 },
  );
  const state = JSON.stringify({ protocol: 3, activeVersion: updated });
  fs.writeFileSync(statePath, state);
  const settings = {
    keepAwakeWhileAgentsWork: true,
    sourceControlHosts: { "github.com": { enabled: true } },
    backgroundActivity: { schemaVersion: 1, profile: "performance", overrides: {} },
  };
  fs.writeFileSync(settingsPath, JSON.stringify(settings));
  assert.deepEqual(JSON.parse(run()), ["__service-launcher"]);
  assert.deepEqual(JSON.parse(fs.readFileSync(settingsPath)), {
    ...settings,
    keepAwakeWhileAgentsWork: false,
  });
  const settingsAfterStartup = fs.readFileSync(settingsPath, "utf8");
  assert.deepEqual(JSON.parse(run("connect", "status")), ["connect", "status"]);
  assert.equal(fs.readFileSync(settingsPath, "utf8"), settingsAfterStartup);
  assert.equal(fs.readFileSync(statePath, "utf8"), state);

  fs.writeFileSync(settingsPath, "{invalid json");
  const invalid = spawnSync("/usr/local/bin/t3", [], {
    env: { ...process.env, T3CODE_HOME: home },
    encoding: "utf8",
    timeout: 30000,
  });
  assert.ok(Number.isInteger(invalid.status) && invalid.status !== 0, invalid.stderr);
  assert.equal(fs.readFileSync(settingsPath, "utf8"), "{invalid json");
});

test("concurrent first use leaves one complete runtime and browser", async (t) => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "t3-concurrent-"));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  const versions = await Promise.all(Array.from({ length: 8 }, () => new Promise((resolve, reject) => {
    const child = spawn("/usr/local/bin/t3", ["--version"], {
      env: { ...process.env, T3CODE_HOME: home },
      timeout: 30000,
    });
    let output = "";
    let error = "";
    child.stdout.on("data", (data) => { output += data; });
    child.stderr.on("data", (data) => { error += data; });
    child.on("error", reject);
    child.on("close", (code) => code === 0 ? resolve(output.trim()) : reject(new Error(error)));
  })));
  assert.equal(new Set(versions).size, 1);
  const initial = fs.readFileSync("/opt/t3/version", "utf8").trim();
  assert.deepEqual(fs.readdirSync(path.join(home, "runtime/versions")), [initial]);
  assert.equal(JSON.parse(fs.readFileSync(path.join(home, "runtime/service-state.json"))).activeVersion, initial);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(home, "userdata/settings.json"))), {
    keepAwakeWhileAgentsWork: false,
  });
});

test("prunes stale scratch files on service launch while preserving active files and symlink targets", (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "t3-scratch-test-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const home = path.join(root, "home");
  const scratch = path.join(root, "scratch");
  const external = path.join(root, "external");
  fs.mkdirSync(path.join(home, "runtime/versions/99.0.0"), { recursive: true });
  fs.mkdirSync(scratch, { recursive: true });
  fs.mkdirSync(external, { recursive: true });
  fs.writeFileSync(path.join(home, "runtime/service-state.json"), JSON.stringify({ protocol: 3, activeVersion: "99.0.0" }));
  fs.writeFileSync(path.join(home, "runtime/versions/99.0.0/.install-complete"), "99.0.0");
  fs.writeFileSync(
    path.join(home, "runtime/versions/99.0.0/t3"),
    "#!/usr/bin/env node\nconsole.log(JSON.stringify(process.argv.slice(2)));\n",
    { mode: 0o755 },
  );

  const oldDate = new Date(Date.now() - 15 * 86400 * 1000);
  const oldDir = path.join(scratch, "old-dir");
  const oldFile = path.join(oldDir, "stale.txt");
  fs.mkdirSync(oldDir);
  fs.writeFileSync(oldFile, "stale");
  fs.utimesSync(oldFile, oldDate, oldDate);
  fs.utimesSync(oldDir, oldDate, oldDate);

  const mixedDir = path.join(scratch, "mixed-dir");
  const mixedOld = path.join(mixedDir, "old.txt");
  const mixedFresh = path.join(mixedDir, "fresh.txt");
  fs.mkdirSync(mixedDir);
  fs.writeFileSync(mixedOld, "old");
  fs.writeFileSync(mixedFresh, "fresh");
  fs.utimesSync(mixedOld, oldDate, oldDate);
  fs.utimesSync(mixedDir, oldDate, oldDate);

  const externalFile = path.join(external, "keep.txt");
  fs.writeFileSync(externalFile, "keep");
  fs.utimesSync(externalFile, oldDate, oldDate);
  const oldLink = path.join(scratch, "ext-link");
  fs.symlinkSync(external, oldLink);
  fs.lutimesSync(oldLink, oldDate, oldDate);

  const run = (args, extraEnv = {}) => spawnSync("/usr/local/bin/t3", args, {
    env: { ...process.env, T3CODE_HOME: home, T3_SCRATCH_DIR: scratch, ...extraEnv },
    encoding: "utf8",
    timeout: 30000,
  });

  // Non-service CLI commands must not prune scratch.
  assert.equal(run(["--version"]).status, 0);
  assert.equal(fs.existsSync(oldFile), true);

  // Retention=0 disables pruning.
  assert.equal(run([], { T3_TMP_RETENTION_DAYS: "0" }).status, 0);
  assert.equal(fs.existsSync(oldFile), true);

  // Invalid retention value fails fast.
  const bad = run([], { T3_TMP_RETENTION_DAYS: "abc" });
  assert.notEqual(bad.status, 0);
  assert.match(bad.stderr, /Invalid T3_TMP_RETENTION_DAYS/);

  // Service launch prunes old files, emptied old dirs, and old symlinks without touching fresh files or symlink targets.
  const ok = run([], { T3_TMP_RETENTION_DAYS: "10" });
  assert.equal(ok.status, 0, ok.stderr);
  assert.equal(fs.existsSync(oldFile), false);
  assert.equal(fs.existsSync(oldDir), false);
  assert.equal(fs.existsSync(mixedOld), false);
  assert.equal(fs.existsSync(mixedFresh), true);
  assert.equal(fs.existsSync(mixedDir), true);
  assert.equal(fs.existsSync(oldLink), false);
  assert.equal(fs.readFileSync(externalFile, "utf8"), "keep");
});
