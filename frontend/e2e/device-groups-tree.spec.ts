import { expect, test } from "@playwright/test";

test("SSH groups tree: create, assign one VM twice, expand and collapse without console errors", async ({ page }, info) => {
  const failures: string[] = [];
  page.on("pageerror", (error) => failures.push(error.message));
  page.on("console", (message) => { if (message.type() === "error") failures.push(message.text()); });
  const devices = [
    { id: "vm-1", owner_subject: "test-user", kind: "ssh", name: "K-Lab GPU",
      host: "192.0.2.50", port: 22, username: "robot", auth_type: "private_key",
      status: "verified", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" },
    { id: "vm-2", owner_subject: "test-user", kind: "ssh", name: "AI Cams VM",
      host: "192.0.2.60", port: 22, username: "robot", auth_type: "private_key",
      status: "registered", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" },
  ];
  type Group = { id: string; name: string; description: string | null; device_ids: string[]; created_at: string; updated_at: string };
  let groups: Group[] = [];
  const assignments: Array<{ groupId: string; ids: string[] }> = [];
  await page.route("**/auth/me", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({
    subject: "test-user", username: "qa", email: "qa@example.invalid", roles: [], provider: "keycloak",
  }) }));
  await page.route("**/api/**", (route) => route.fulfill({ status: 200, contentType: "application/json",
    body: route.request().url().includes("/docker/images") ? JSON.stringify({ images: ["ubuntu:24.04"] }) : "[]" }));
  await page.route("**/api/devices", (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(devices) }));
  await page.route("**/api/device-groups**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
    const payload = method === "POST" || method === "PUT" || method === "PATCH" ? request.postDataJSON() : {};
    if (path === "/api/device-groups" && method === "GET") {
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(groups) });
    } else if (path === "/api/device-groups" && method === "POST") {
      const g: Group = { id: `group-${groups.length + 1}`, name: payload.name, description: payload.description || null,
        device_ids: [], created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" };
      groups = [...groups, g];
      await route.fulfill({ status: 201, contentType: "application/json", body: JSON.stringify(g) });
    } else {
      const match = path.match(/^\/api\/device-groups\/(group-\d+)(\/devices)?$/);
      if (match && method === "PUT" && match[2]) {
        assignments.push({ groupId: match[1], ids: payload.device_ids });
        groups = groups.map((g) => g.id === match[1] ? { ...g, device_ids: payload.device_ids } : g);
        await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(groups.find((g) => g.id === match[1])) });
      } else {
        await route.fulfill({ status: 404, contentType: "application/json", body: "{}" });
      }
    }
  });

  await page.goto("/devices");
  await expect(page.getByRole("heading", { name: "Devices" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Ungrouped/ })).toBeVisible();
  const deviceLabel = page.getByRole("table").getByText("K-Lab GPU");
  await expect(deviceLabel).toBeVisible();
  expect(await deviceLabel.evaluate((element) => element.getBoundingClientRect().width)).toBeGreaterThan(30);
  await page.getByRole("button", { name: "New group" }).click();
  await page.getByRole("dialog").getByRole("textbox", { name: "Group name" }).fill("K-Lab 5090s");
  await page.getByRole("dialog").getByRole("button", { name: "Create group" }).click();
  await expect(page.getByRole("button", { name: /^K-Lab 5090s/ })).toBeVisible();

  await page.getByRole("button", { name: "Assign groups for K-Lab GPU" }).click();
  await page.getByRole("dialog").getByRole("checkbox", { name: "K-Lab 5090s" }).check();
  await expect.poll(() => assignments.length).toBe(1);
  await page.getByRole("dialog").getByRole("button", { name: "Close" }).click();
  await expect(page.getByRole("button", { name: /^K-Lab 5090s/ })).toHaveAttribute("aria-expanded", "true");

  await page.getByRole("button", { name: "New group" }).click();
  await page.getByRole("dialog").getByRole("textbox", { name: "Group name" }).fill("Research");
  await page.getByRole("dialog").getByRole("button", { name: "Create group" }).click();
  await page.getByRole("button", { name: "Assign groups for K-Lab GPU" }).click();
  await page.getByRole("dialog").getByRole("checkbox", { name: "Research" }).check();
  await expect.poll(() => assignments.length).toBe(2);
  expect(assignments).toEqual([{ groupId: "group-1", ids: ["vm-1"] }, { groupId: "group-2", ids: ["vm-1"] }]);
  await page.getByRole("dialog").getByRole("button", { name: "Close" }).click();
  await expect(page.getByRole("table").getByText("K-Lab GPU")).toHaveCount(2);
  await page.screenshot({ path: info.outputPath("device-groups-tree.png"), fullPage: true, animations: "disabled" });
  await page.getByRole("button", { name: /^Research/ }).click();
  await expect(page.getByRole("table").getByText("K-Lab GPU")).toHaveCount(1);
  await page.getByRole("button", { name: "List" }).click();
  await expect(page.getByRole("table").getByText("K-Lab GPU")).toHaveCount(1);
  expect(failures).toEqual([]);
});
