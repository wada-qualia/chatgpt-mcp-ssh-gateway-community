import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { DeviceGroupsPanel } from "../libs/pages/src/DeviceGroupsPanel";
import i18n from "../src/shared/i18n";
import type { Device, DeviceGroup } from "../src/generated/client";

afterEach(async () => {
  cleanup();
  vi.unstubAllGlobals();
  await i18n.changeLanguage("en");
});

const devices: Device[] = [
  { id: "first", owner_subject: "dev:developer", name: "K-Lab GPU", kind: "ssh",
    host: "192.0.2.50", port: 22, username: "robot", auth_type: "agent",
    status: "verified", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" },
  { id: "second", owner_subject: "dev:developer", name: "AI Cams VM", kind: "ssh",
    host: "192.0.2.60", port: 22, username: "robot", auth_type: "agent",
    status: "registered", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" },
];

function setup() {
  let groups: DeviceGroup[] = [];
  let nextId = 0;
  const deleteDevice = vi.fn();
  const selectDevice = vi.fn();
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const payload = JSON.parse(String(init?.body || "{}"));
    if (path === "/api/device-groups" && !init?.method) {
      return Promise.resolve(new Response(JSON.stringify(groups), { status: 200 }));
    }
    if (path === "/api/device-groups" && init?.method === "POST") {
      const group = {
        id: `group-${++nextId}`, name: String(payload.name),
        description: payload.description || null, device_ids: [] as string[],
        created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
      };
      groups = [...groups, group];
      return Promise.resolve(new Response(JSON.stringify(group), { status: 201 }));
    }
    const match = path.match(/^\/api\/device-groups\/(group-\d+)(\/devices)?$/);
    if (match && init?.method === "PUT" && match[2]) {
      groups = groups.map((group) => group.id === match[1] ? { ...group, device_ids: payload.device_ids } : group);
      return Promise.resolve(new Response(JSON.stringify(groups.find((group) => group.id === match[1])), { status: 200 }));
    }
    if (match && init?.method === "PATCH") {
      groups = groups.map((group) => group.id === match[1] ? { ...group, name: payload.name, description: payload.description } : group);
      return Promise.resolve(new Response(JSON.stringify(groups.find((group) => group.id === match[1])), { status: 200 }));
    }
    if (match && init?.method === "DELETE") {
      groups = groups.filter((group) => group.id !== match[1]);
      return Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 }));
    }
    return Promise.resolve(new Response(JSON.stringify({ detail: "Not found" }), { status: 404 }));
  });
  vi.stubGlobal("fetch", fetchMock);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <DeviceGroupsPanel devices={devices} tableProps={{
        devices, onDelete: deleteDevice, onSearch: vi.fn(), onSelect: selectDevice,
        onTestConnection: vi.fn(), search: "", total: devices.length,
      }} />
    </QueryClientProvider>,
  );
  return { fetchMock, deleteDevice, selectDevice };
}

async function createGroup(name: string) {
  fireEvent.click(screen.getByRole("button", { name: "New group" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByRole("textbox", { name: "Group name" }), { target: { value: name } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Create group" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
}

test("tree table shows Ungrouped and creates a collapsible group without losing device rows", async () => {
  setup();
  await screen.findByRole("button", { name: /Ungrouped/ });
  expect(screen.getByText("K-Lab GPU")).toBeTruthy();
  expect(screen.getByText("AI Cams VM")).toBeTruthy();
  await createGroup("K-Lab 5090s");
  const group = await screen.findByRole("button", { name: /^K-Lab 5090s/ });
  expect(group.getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(group);
  expect(group.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(group);
  expect(group.getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "List" }));
  expect(screen.queryByRole("button", { name: /Ungrouped/ })).toBeNull();
});

test("one VM can be assigned to multiple groups from its row without changing device identity", async () => {
  const { fetchMock, selectDevice } = setup();
  await screen.findByRole("button", { name: /Ungrouped/ });
  await createGroup("K-Lab GPUs");
  await createGroup("Research devices");
  fireEvent.click(screen.getByRole("button", { name: "Assign groups for K-Lab GPU" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("checkbox", { name: "K-Lab GPUs" }));
  await waitFor(() => expect(fetchMock.mock.calls.some(([url, init]) =>
    String(url).endsWith("/group-1/devices") && init?.method === "PUT" &&
    JSON.parse(String(init.body)).device_ids.includes("first"))).toBe(true));
  fireEvent.click(within(dialog).getByRole("checkbox", { name: "Research devices" }));
  await waitFor(() => expect(fetchMock.mock.calls.some(([url, init]) =>
    String(url).endsWith("/group-2/devices") && init?.method === "PUT" &&
    JSON.parse(String(init.body)).device_ids.includes("first"))).toBe(true));
  fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.getAllByText("K-Lab GPU").length).toBe(2));
  expect(selectDevice).not.toHaveBeenCalled();
});

test("deleting a group requires confirmation and never deletes the VM", async () => {
  const { fetchMock, deleteDevice } = setup();
  await screen.findByRole("button", { name: /Ungrouped/ });
  await createGroup("AI Cams VMs");
  fireEvent.click(screen.getByRole("button", { name: "Edit group AI Cams VMs" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete group" }));
  expect(fetchMock.mock.calls.some(([url, init]) => String(url).endsWith("group-1") && init?.method === "DELETE")).toBe(false);
  fireEvent.click(within(dialog).getByRole("button", { name: /Delete this group/ }));
  await waitFor(() => expect(fetchMock.mock.calls.some(([url, init]) => String(url).endsWith("group-1") && init?.method === "DELETE")).toBe(true));
  expect(deleteDevice).not.toHaveBeenCalled();
});

test("Russian locale retains tree/list and row-local group assignment labels", async () => {
  await i18n.changeLanguage("ru");
  setup();
  await screen.findByRole("button", { name: /Без группы/ });
  expect(screen.getByRole("button", { name: "Новая группа" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Список" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Новая группа" }));
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByRole("textbox", { name: "Название группы" })).toBeTruthy();
  expect(within(dialog).getByRole("button", { name: "Создать" })).toBeTruthy();
});
