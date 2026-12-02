import { expect, test } from '@playwright/test';

test('MCP token analytics direct navigation and owner-scoped session drilldown', async ({ page }, info) => {
  const errors: string[] = [];
  const failedRequests: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  page.on('requestfailed', (request) => failedRequests.push(request.url()));

  const chatSessionRef = 'a'.repeat(64);
  const metadata = {
    measurement_kind: 'heuristic_estimate',
    estimator_id: 'characters_divided_by_four_ceil_v1',
    scope: 'gateway_mcp_tool_calls_only',
    session_identity: 'owner_scoped_hmac_sha256_of_openai_session',
  };

  await page.route('**/auth/me', (route) =>
    route.fulfill({ json: {
      subject: 'e2e:token-analytics',
      username: 'tester',
      roles: ['gateway-user'],
      provider: 'keycloak',
    } }),
  );
  await page.route('**/api/**', (route) => {
    const pathname = new URL(route.request().url()).pathname;
    let response: unknown = {};
    if (pathname === '/api/account/settings') {
      response = { ui_language: 'en', ssh_command_profile: 'inherit' };
    } else if (pathname === '/api/mcp-usage/summary') {
      response = { ...metadata, calls: 3, input_tokens: 120, output_tokens: 230,
        total_tokens: 350, errors: 0, attributed_calls: 2, unattributed_calls: 1 };
    } else if (pathname === '/api/mcp-usage/chats') {
      response = { ...metadata, items: [{
        chat_session_ref: chatSessionRef, calls: 2, input_tokens: 100,
        output_tokens: 200, total_tokens: 300, errors: 0,
        first_seen_at: '2026-10-18T12:00:00Z',
        last_seen_at: '2026-10-18T14:00:00Z',
      }] };
    } else if (pathname === '/api/mcp-usage/tools') {
      response = { ...metadata, items: [{
        tool_name: 'mcp_catalog_search', calls: 2,
        input_tokens: 100, output_tokens: 200, total_tokens: 300, errors: 0,
      }] };
    } else if (pathname === '/api/mcp-usage/daily') {
      response = { ...metadata, items: [{
        day: '2026-10-18', calls: 2,
        input_tokens: 100, output_tokens: 200, total_tokens: 300, errors: 0,
      }] };
    } else if (pathname === '/api/docker/images') {
      response = { images: [] };
    } else {
      response = [];
    }
    return route.fulfill({ json: response });
  });

  const navigation = await page.goto('/token-analytics');
  expect(navigation?.status()).toBe(200);
  await expect(page.getByRole('heading', { name: 'MCP token analytics' })).toBeVisible();
  await expect(page.locator('.mcp-usage-metrics')).toContainText('350');
  await expect(page.getByText('mcp_catalog_search')).toBeVisible();

  const filteredRequest = page.waitForResponse((response) =>
    response.url().includes('chat_session_ref=') &&
    response.request().method() === 'GET',
  );
  const chat = page.getByRole('button', { name: /aaaaaaaaaa…aaaaaa/ });
  await chat.click();
  await filteredRequest;
  await expect(chat).toHaveAttribute('aria-pressed', 'true');

  await page.screenshot({ path: info.outputPath('mcp-token-analytics.png'), fullPage: true });
  expect(errors).toEqual([]);
  expect(failedRequests).toEqual([]);
});
