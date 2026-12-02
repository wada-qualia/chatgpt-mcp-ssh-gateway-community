import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { DeviceDetailPanel, type GatewayDevice } from "@gateway/components";
import "../src/shared/i18n";

afterEach(cleanup);

const device: GatewayDevice = {
  id: "rf060c-device",
  name: "Engineering workstation",
  host: "192.0.2.45",
  port: 22,
  username: "operator",
  auth_type: "private_key",
  status: "verified",
};

function renderDevice(selected?: GatewayDevice) {
  const onClose = vi.fn();
  const onDelete = vi.fn();
  const onTestConnection = vi.fn();
  const onUpdate = vi.fn();

  const view = render(
    <DeviceDetailPanel
      selected={selected}
      thinClients={2}
      workspaces={3}
      onClose={onClose}
      onDelete={onDelete}
      onTestConnection={onTestConnection}
      onUpdate={onUpdate}
    />,
  );

  return { ...view, onClose, onDelete, onTestConnection, onUpdate };
}

test("device detail safely renders an empty selection", () => {
  renderDevice();

  expect(document.querySelector(".detail-panel")).not.toBeNull();
  expect(screen.queryByRole("button", { name: /test connection/i })).not.toBeInTheDocument();
});

test("device detail preserves connection test and confirmed delete callbacks", () => {
  const { onDelete, onTestConnection, onClose } = renderDevice(device);

  expect(screen.getByRole("heading", { name: "Engineering workstation" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /test connection/i }));
  expect(onTestConnection).toHaveBeenCalledWith(device.id);

  fireEvent.click(screen.getByRole("button", { name: /^delete$/i }));
  const dialog = screen.getByRole("dialog");
  expect(onDelete).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole("button", { name: /cancel/i }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /^delete$/i }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: /delete device/i }));
  expect(onDelete).toHaveBeenCalledExactlyOnceWith(device.id);

  fireEvent.click(screen.getByRole("button", { name: /close/i }));
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("device detail does not keep a previous device edit state after selection changes", () => {
  const { rerender, onClose, onDelete, onTestConnection, onUpdate } = renderDevice(device);

  fireEvent.click(screen.getByRole("button", { name: /^edit$/i }));
  fireEvent.change(screen.getByLabelText("Device name"), { target: { value: "Unsubmitted edit" } });

  rerender(
    <DeviceDetailPanel
      selected={{ ...device, id: "rf060c-second", name: "Second workstation" }}
      thinClients={2}
      workspaces={3}
      onClose={onClose}
      onDelete={onDelete}
      onTestConnection={onTestConnection}
      onUpdate={onUpdate}
    />,
  );

  expect(screen.getByRole("heading", { name: "Second workstation" })).toBeInTheDocument();
  expect(screen.queryByDisplayValue("Unsubmitted edit")).not.toBeInTheDocument();
  expect(onUpdate).not.toHaveBeenCalled();
});
