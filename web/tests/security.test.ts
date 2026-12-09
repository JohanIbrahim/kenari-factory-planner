import assert from "node:assert/strict";
import { createHash, randomBytes } from "node:crypto";
import { test } from "node:test";

import { pagePolicy } from "../server/utils/csp.ts";

const secret = () => randomBytes(32).toString("base64url");
const names = ["PLANNER_TOKEN", "APPROVER_TOKEN", "ENGINE_PLANNER_TOKEN", "ENGINE_APPROVER_TOKEN"];

async function freshCredentials(values: Record<string, string | undefined>) {
  for (const name of [...names, "ENGINE_URL"]) delete process.env[name];
  Object.assign(process.env, values);
  // A new module instance per case, because credentials are cached after the first read.
  return import(`../server/utils/credentials.ts?case=${Math.random()}`);
}

test("browser tokens map to their roles and nothing else", async () => {
  const values = Object.fromEntries(names.map((name) => [name, secret()]));
  const { roleForAuthorization } = await freshCredentials(values);
  assert.equal(roleForAuthorization(`Bearer ${values.PLANNER_TOKEN}`), "planner");
  assert.equal(roleForAuthorization(`bearer ${values.APPROVER_TOKEN}`), "approver");
  assert.equal(roleForAuthorization(`Bearer ${values.ENGINE_APPROVER_TOKEN}`), null);
  assert.equal(roleForAuthorization(`Basic ${values.APPROVER_TOKEN}`), null);
  assert.equal(roleForAuthorization(undefined), null);
});

test("secrets must be long, whitespace-free and all different", async () => {
  const shared = secret();
  for (const values of [
    { PLANNER_TOKEN: "short", APPROVER_TOKEN: secret(), ENGINE_PLANNER_TOKEN: secret(), ENGINE_APPROVER_TOKEN: secret() },
    { PLANNER_TOKEN: shared, APPROVER_TOKEN: shared, ENGINE_PLANNER_TOKEN: secret(), ENGINE_APPROVER_TOKEN: secret() },
    { PLANNER_TOKEN: secret(), APPROVER_TOKEN: `${secret()} x`, ENGINE_PLANNER_TOKEN: secret(), ENGINE_APPROVER_TOKEN: secret() },
    { APPROVER_TOKEN: secret(), ENGINE_PLANNER_TOKEN: secret(), ENGINE_APPROVER_TOKEN: secret() },
  ]) {
    const { credentials } = await freshCredentials(values);
    assert.throws(() => credentials());
  }
});

test("the engine address must be loopback http", async () => {
  const { engineBaseUrl } = await freshCredentials({});
  assert.equal(engineBaseUrl("http://127.0.0.1:8092"), "http://127.0.0.1:8092");
  assert.equal(engineBaseUrl("http://localhost:8092/"), "http://127.0.0.1:8092");
  for (const url of ["http://192.168.1.5:8092", "https://127.0.0.1:8092", "http://127.0.0.1", "http://127.0.0.1:8092/api"]) {
    assert.throws(() => engineBaseUrl(url), undefined, url);
  }
});

test("the page policy lists exactly the inline scripts by hash", () => {
  const inline = "window.__NUXT__={}";
  const html = `<script type="importmap">{"imports":{}}</script><script type="module" src="/_nuxt/a.js"></script>`
    + `<script>${inline}</script><script type="application/json" id="__NUXT_DATA__">[1]</script>`;
  const policy = pagePolicy(html);
  const hash = (text: string) => `'sha256-${createHash("sha256").update(text).digest("base64")}'`;
  assert.ok(policy.includes(hash(inline)));
  assert.ok(policy.includes(hash('{"imports":{}}')));
  assert.equal(policy.match(/sha256-/g)?.length, 2);
  assert.ok(policy.startsWith("default-src 'self'"));
  assert.ok(!policy.includes("unsafe-inline"));
});
