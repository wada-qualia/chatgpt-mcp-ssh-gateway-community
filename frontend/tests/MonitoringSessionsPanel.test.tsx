import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import {
  MonitoringSessionsPanel,
  type GatewayCommandSession,
} from "../libs/components/src/index";

afterEach(() => {
  cleanup();
});

function session(
  id: string,
  name: string,
  status: string,
  chatContextId: string | null,
): GatewayCommandSession {
  return {
    chat_context_id: chatContextId,
    command: name,
    completed_at: null,
    cwd: "/tmp/monitoring",
    exit_code: null,
    id,
    line_count: 2,
    meta: { hostname: "worker-1" },
    name,
    origin: "thin_client",
    resource_id: "thin-1",
    status,
    updated_at: "2026-11-18T12:00:00Z",
  };
}

test("monitoring component retains session filtering, selection and termination", () => {
  const onSelect = vi.fn();
  const onTerminate = vi.fn();
  const onForceTerminate = vi.fn();

  render(
    <MonitoringSessionsPanel
      chatContexts={[]}
      fileChanges={[]}
      onForceTerminate={onForceTerminate}
      onSelect={onSelect}
      onTerminate={onTerminate}
      sessions={[
        session("running-1", "Active deployment", "running", "chat-1"),
        session("complete-1", "Completed backup", "completed", null),
      ]}
      toolCalls={[]}
    />,
  );

  expect(screen.getByText("2 sessions")).toBeInTheDocument();
  const activeRow = screen.getByText("Active deployment").closest("tr");
  expect(activeRow).not.toBeNull();
  fireEvent.click(within(activeRow!).getByRole("button", { name: "Stop" }));
  fireEvent.click(within(activeRow!).getByRole("button", { name: "Kill" }));
  expect(onTerminate).toHaveBeenCalledWith("running-1");
  expect(onForceTerminate).toHaveBeenCalledWith("running-1");
  expect(onSelect).not.toHaveBeenCalled();

  const completedRow = screen.getByText("Completed backup").closest("tr");
  expect(within(completedRow!).getByRole("button", { name: "Stop" })).toBeDisabled();
  fireEvent.click(completedRow!);
  expect(onSelect).toHaveBeenCalledWith("complete-1");

  fireEvent.change(screen.getByRole("combobox"), { target: { value: "unscoped" } });
  expect(screen.getByText("1 session")).toBeInTheDocument();
  expect(screen.queryByText("Active deployment")).not.toBeInTheDocument();
  expect(screen.getByText("Completed backup")).toBeInTheDocument();
});

test("monitoring component retains selected terminal output and metadata", () => {
  render(
    <MonitoringSessionsPanel
      chatContexts={[]}
      fileChanges={[]}
      onForceTerminate={vi.fn()}
      onSelect={vi.fn()}
      onTerminate={vi.fn()}
      output={{
        end_line: 2,
        lines: [
          {
            agent_requested: false,
            auto_sent: true,
            line: 1,
            stream: "stdout",
            text: "Ready for launch",
            timestamp: null,
          },
          {
            agent_requested: true,
            auto_sent: false,
            line: 2,
            stream: "stderr",
            text: "Retry suggested",
            timestamp: null,
          },
        ],
        session_id: "running-1",
        start_line: 1,
        total_lines: 2,
      }}
      selectedId="running-1"
      sessions={[session("running-1", "Active deployment", "running", null)]}
      toolCalls={[]}
    />,
  );

  const terminal = document.querySelector(".terminal-output-panel");
  expect(terminal).not.toBeNull();
  expect(within(terminal as HTMLElement).getByText("Ready for launch")).toBeInTheDocument();
  expect(within(terminal as HTMLElement).getByText("Retry suggested")).toBeInTheDocument();
  expect(terminal?.querySelector(".output-line.stdout")).not.toBeNull();
  expect(terminal?.querySelector(".output-line.stderr")).not.toBeNull();
});
