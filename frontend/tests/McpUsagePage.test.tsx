import { afterEach, expect, test, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { api } from '../src/generated/client';
import { McpUsagePage } from '../libs/pages/src/McpUsagePage';

const metadata = {
  measurement_kind: 'heuristic_estimate' as const,
  estimator_id: 'characters_divided_by_four_ceil_v1',
  scope: 'gateway_mcp_tool_calls_only' as const,
  session_identity: 'owner_scoped_hmac_sha256_of_openai_session',
};

const session = 'a'.repeat(64);

afterEach(() => {
  vi.restoreAllMocks();
});

test('renders scoped MCP token estimates and filters tool usage by session', async () => {
  vi.spyOn(api, 'mcpUsageSummary').mockResolvedValue({
    ...metadata,
    calls: 3,
    input_tokens: 100,
    output_tokens: 300,
    total_tokens: 400,
    errors: 0,
    attributed_calls: 2,
    unattributed_calls: 1,
  });
  vi.spyOn(api, 'mcpUsageChats').mockResolvedValue({
    ...metadata,
    items: [{
      chat_session_ref: session,
      calls: 2,
      input_tokens: 80,
      output_tokens: 250,
      total_tokens: 330,
      errors: 0,
      first_seen_at: '2026-10-17T12:00:00Z',
      last_seen_at: '2026-10-18T14:00:00Z',
    }],
  });
  const tools = vi.spyOn(api, 'mcpUsageTools').mockResolvedValue({
    ...metadata,
    items: [{
      tool_name: 'ssh_device_run_command',
      calls: 2,
      input_tokens: 80,
      output_tokens: 250,
      total_tokens: 330,
      errors: 0,
    }],
  });
  vi.spyOn(api, 'mcpUsageDaily').mockResolvedValue({
    ...metadata,
    items: [{
      day: '2026-10-18',
      calls: 2,
      input_tokens: 80,
      output_tokens: 250,
      total_tokens: 330,
      errors: 0,
    }],
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  render(
    <QueryClientProvider client={client}>
      <McpUsagePage />
    </QueryClientProvider>,
  );

  expect(await screen.findByText('ssh_device_run_command')).toBeInTheDocument();
  expect(screen.getByText(/Heuristic estimates|Эвристическая оценка/)).toBeInTheDocument();
  expect(screen.getByText(/aaaaaaaaaa…aaaaaa/)).toBeInTheDocument();
  expect(screen.queryByText(session)).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: /aaaaaaaaaa…aaaaaa/ }));
  await waitFor(() => {
    expect(tools).toHaveBeenCalledWith(expect.any(String), session);
  });
});
