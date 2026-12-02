import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';
import { DeviceDetailPanel } from '@gateway/components';
import '../src/shared/i18n';

afterEach(cleanup);

const device = { id: 'device-sudo-test', name: 'Key device', kind: 'ssh', host: '192.0.2.1', port: 22,
  username: 'user', auth_type: 'private_key', status: 'verified', owner_subject: 'test-owner',
  created_at: '', updated_at: '' };

function editDevice() {
  const onUpdate = vi.fn();
  render(<DeviceDetailPanel selected={device} onClose={() => {}} onDelete={() => {}}
    onTestConnection={() => {}} onUpdate={onUpdate} thinClients={0} workspaces={0} />);
  fireEvent.click(screen.getByRole('button', { name: /edit/i }));
  return onUpdate;
}

test('updates separate masked sudo password without sending SSH key', () => {
  const onUpdate = editDevice();
  const input = screen.getByLabelText('Sudo password');
  expect(input).toHaveAttribute('type', 'password');
  fireEvent.change(input, { target: { value: 'synthetic-sudo-test-value' } });
  fireEvent.click(screen.getByRole('button', { name: /^save$/i }));
  expect(onUpdate).toHaveBeenCalledWith(device.id, expect.objectContaining({
    sudo_password: 'synthetic-sudo-test-value', private_key: undefined,
  }));
});

test('blank sudo input preserves the credential', () => {
  const onUpdate = editDevice();
  fireEvent.click(screen.getByRole('button', { name: /^save$/i }));
  expect(onUpdate.mock.calls[0][1].sudo_password).toBeUndefined();
});

test('clearing sudo is explicit and sends null', () => {
  const onUpdate = editDevice();
  fireEvent.click(screen.getByLabelText('Clear saved sudo password'));
  expect(screen.getByLabelText('Sudo password')).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: /^save$/i }));
  expect(onUpdate.mock.calls[0][1].sudo_password).toBeNull();
});
