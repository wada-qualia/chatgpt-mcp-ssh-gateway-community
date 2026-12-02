import { expect, test } from "@playwright/test";

test("device detail preserves SSH editing, credential payload and scoped API requests", async ({ page }) => {
  const errors: string[] = [];
  const requests: string[] = [];
  let updated: Record<string, unknown> | null = null;

  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("requestfailed", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/")) {
      errors.push(request.url());
    }
  });

  const device = {
    id: "device-rf060c",
    owner_subject: "test-user",
    kind: "ssh",
    name: "RF060C workstation",
    host: "192.0.2.55",
    port: 22,
    username: "operator",
    auth_type: "private_key",
    status: "verified",
    created_at: "2026-11-18T12:00:00Z",
    updated_at: "2026-11-18T12:00:00Z"
  };

  await page.route("**/auth/me", (route) => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({
      subject: "test-user",
      username: "e2e",
      email: "e2e@example.invalid",
      roles: [],
      provider: "keycloak"
    })
  }));

  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();
    requests.push(`${method} ${path}`);

    if (path === "/api/devices" && method === "GET") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify([device]) });
      return;
    }
    if (path === "/api/devices/device-rf060c" && method === "PATCH") {
      updated = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(device) });
      return;
    }
    if (path === "/api/docker/images") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ images: ["ubuntu:24.04"] }) });
      return;
    }

    await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
  });

  await page.goto("/devices");
  const detail = page.locator(".detail-panel");
  await expect(detail.getByRole("heading", { name: "RF060C workstation" })).toBeVisible();
  await expect(detail.locator(".readiness-badge.ready")).toBeVisible();

  await detail.getByRole("button", { name: "Edit", exact: true }).click();
  await detail.getByLabel("Device name").fill("RF060C updated workstation");
  await detail.getByRole("textbox", { name: "Sudo password", exact: true }).fill("fixture-00000");
  await detail.getByRole("button", { name: "Save", exact: true }).click();

  await expect.poll(() => updated).not.toBeNull();
  expect(updated).toMatchObject({
    auth_type: "private_key",
    name: "RF060C updated workstation",
    sudo_password: "fixture-00000"
  });
  expect(updated?.private_key).toBeUndefined();
  expect(requests).toContain("PATCH /api/devices/device-rf060c");
  expect(errors).toEqual([]);
});
