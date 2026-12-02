import { expect, test } from "@playwright/test";

test("monitoring remote preserves session selection, terminal output and API scoping", async ({ page }) => {
  const errors: string[] = [];
  const apiRequests: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("requestfailed", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/")) {
      errors.push(`Failed API request: ${request.url()}`);
    }
  });

  await page.route("**/auth/me", (route) => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({
      subject: "monitoring-e2e",
      username: "monitoring-qa",
      email: "monitoring@example.invalid",
      roles: [],
      provider: "keycloak"
    })
  }));

  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    apiRequests.push(`${path}${url.search}`);

    let body: unknown = [];
    if (path === "/api/command-sessions") {
      body = [{
        id: "monitor-session-1",
        chat_context_id: null,
        command: "echo smoke",
        completed_at: null,
        cwd: "/tmp/e2e",
        exit_code: null,
        line_count: 1,
        meta: { hostname: "worker-e2e" },
        name: "RF060B monitoring smoke",
        origin: "thin_client",
        resource_id: "thin-e2e",
        status: "running",
        updated_at: "2026-11-18T12:00:00Z"
      }];
    } else if (path === "/api/command-sessions/monitor-session-1/output") {
      body = {
        session_id: "monitor-session-1",
        start_line: 1,
        end_line: 1,
        total_lines: 1,
        lines: [{
          line: 1,
          stream: "stdout",
          text: "RF060B browser output verified",
          timestamp: "2026-11-18T12:00:00Z",
          auto_sent: false,
          agent_requested: true
        }]
      };
    } else if (path === "/api/docker/images") {
      body = { images: ["ubuntu:24.04"] };
    } else if (path === "/api/account/settings") {
      body = {
        ui_language: "en",
        ssh_command_profile: "unrestricted",
        ssh_command_profile_override: null,
        ssh_command_profile_default: "unrestricted",
        raw_commands_enabled: true,
        deny_patterns_enabled: false
      };
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(body)
    });
  });

  await page.goto("/monitoring");
  await expect(page.getByRole("heading", { name: "Monitoring" })).toBeVisible();
  const row = page.getByRole("row").filter({ hasText: "RF060B monitoring smoke" });
  await expect(row).toBeVisible();
  await expect(page.getByText("1 session")).toBeVisible();
  await expect(row.getByRole("button", { name: "Stop" })).toBeEnabled();

  await row.click();
  await expect(page.locator(".terminal-output-panel")).toContainText("RF060B browser output verified");
  expect(apiRequests.some((path) => path === "/api/command-sessions")).toBe(true);
  expect(apiRequests.some((path) => path.startsWith("/api/command-sessions/monitor-session-1/output"))).toBe(true);
  expect(errors).toEqual([]);
});
