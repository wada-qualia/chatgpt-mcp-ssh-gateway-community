import { tr } from "./translation";

export function sshReadinessLabel(status: string) {
  if (status === "verified") return tr("devices.readiness.mcpReady");
  if (status === "reachable") return tr("devices.readiness.tcpOnly");
  if (status === "host_key_untrusted") return tr("devices.readiness.hostKeyUntrusted");
  if (status === "auth_failed") return tr("devices.readiness.authFailed");
  if (status === "unreachable") return tr("devices.readiness.unreachable");
  return tr("devices.readiness.needsTest");
}

export function sshReadinessClass(status: string) {
  if (status === "verified") return "ready";
  if (status === "reachable" || status === "registered") return "partial";
  if (status === "auth_failed" || status === "host_key_untrusted" || status === "unreachable") return "blocked";
  return "partial";
}

export function sshMcpToolSummary(status: string) {
  if (status === "verified") return tr("devices.mcp.readyDetail");
  if (status === "auth_failed") return tr("devices.mcp.credentialsAttention");
  if (status === "host_key_untrusted") return tr("devices.mcp.fingerprintBlocked");
  if (status === "unreachable") return tr("devices.mcp.hostBlocked");
  return tr("devices.mcp.runTest");
}
