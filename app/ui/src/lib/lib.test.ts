import { expect, test } from "vitest";
import { diffConfigs } from "./diff";
import { isSecretKey, redact, secretPaths } from "./secrets";

test("secret keys are recognised by word segments, like the server", () => {
  for (const k of ["api_key", "apiKey", "access-token", "client_secret", "password", "GOOGLE_API_KEY"]) expect(isSecretKey(k)).toBe(true);
  for (const k of ["max_tokens", "tokens_in", "model", "host_env", "monkey"]) expect(isSecretKey(k)).toBe(false);
  expect(secretPaths({ providers: { claude: { options: { apiKey: "x" }, model: "sk-ant-123" } } })).toEqual(["providers.claude.options.apiKey", "providers.claude.model"]);
  expect(redact({ a: { token: "t" }, b: "AIza123" })).toEqual({ a: { token: "«redacted»" }, b: "«redacted»" });
});

test("config diff lists changed, added and removed leaves", () => {
  const rows = diffConfigs({ k: 3, allowed: { net_delay: ["restart_pod"] }, x: 1 }, { k: 2, allowed: { net_delay: ["restart_pod"] }, y: true });
  expect(rows).toEqual([
    { path: "k", kind: "changed", from: "3", to: "2" },
    { path: "x", kind: "removed", from: "1", to: undefined },
    { path: "y", kind: "added", from: undefined, to: "true" },
  ]);
});
