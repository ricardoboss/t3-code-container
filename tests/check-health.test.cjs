const assert = require("node:assert/strict");
const { execFile } = require("node:child_process");
const { createServer } = require("node:http");
const { test } = require("node:test");
const { promisify } = require("node:util");

const run = promisify(execFile);

async function serveDescriptor(t, descriptor, status = 200) {
  const server = createServer((request, response) => {
    if (request.url !== "/.well-known/t3/environment") {
      response.writeHead(404).end();
      return;
    }
    response.writeHead(status).end(JSON.stringify(descriptor));
  });
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  t.after(() => new Promise((resolve) => server.close(resolve)));
  return server.address().port;
}

for (const { name, localStatus, remoteDescriptor, remoteStatus, error } of [
  { name: "accepts matching IDs", remoteDescriptor: { environmentId: "this-server" } },
  { name: "reports a failed local request", localStatus: 503, error: /Local T3/ },
  { name: "reports a missing remote URL", error: /Set T3_HEALTH_REMOTE_URL/ },
  {
    name: "reports a failed remote request",
    remoteDescriptor: {},
    remoteStatus: 502,
    error: /remote route did not return/,
  },
  { name: "rejects a missing remote ID", remoteDescriptor: {}, error: /remote route did not return/ },
  {
    name: "rejects a different environment",
    remoteDescriptor: { environmentId: "other-server" },
    error: /different T3 environment/,
  },
]) {
  test(name, async (t) => {
    const localPort = await serveDescriptor(t, { environmentId: "this-server" }, localStatus);
    const remotePort = remoteDescriptor && (await serveDescriptor(t, remoteDescriptor, remoteStatus));
    const probe = run("/usr/local/bin/check-health", [], {
      timeout: 20_000,
      env: {
        ...process.env,
        NO_PROXY: "127.0.0.1",
        T3CODE_PORT: String(localPort),
        T3_HEALTH_REMOTE_URL: remotePort ? `http://127.0.0.1:${remotePort}/` : "",
      },
    });

    if (error) {
      await assert.rejects(probe, { code: 1, stderr: error });
    } else {
      assert.match((await probe).stdout, /Local T3 and the remote route are reachable/);
    }
  });
}
