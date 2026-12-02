import { expect, test } from "vitest";
import { sshReadinessClass, sshReadinessLabel, sshMcpToolSummary } from "../libs/components/src/deviceReadiness";
import "../src/shared/i18n";

test.each([
  ["verified", "ready"],
  ["reachable", "partial"],
  ["registered", "partial"],
  ["auth_failed", "blocked"],
  ["host_key_untrusted", "blocked"],
  ["unreachable", "blocked"],
  ["unknown", "partial"],
])("device readiness state %s preserves CSS class %s", (status, expected) => {
  expect(sshReadinessClass(status)).toBe(expected);
});

test("device table and detail panel share nonempty readiness and MCP labels", () => {
  for (const status of ["verified", "reachable", "auth_failed", "host_key_untrusted", "unreachable"]) {
    expect(sshReadinessLabel(status).length).toBeGreaterThan(0);
    expect(sshMcpToolSummary(status).length).toBeGreaterThan(0);
  }
});
