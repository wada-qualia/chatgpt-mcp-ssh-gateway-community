import { describe, expect, it } from 'vitest';
import {
  displayValue,
  formatDate,
  surfaces,
  type RegistrySurfaceId
} from '../libs/pages/src/registryModel';

describe('registry model contract', () => {
  it('preserves all six registry surfaces and their first tabs', () => {
    const ids: RegistrySurfaceId[] = [
      'activity',
      'collaboration',
      'coordination',
      'autonomy',
      'operations',
      'administration'
    ];

    expect(Object.keys(surfaces)).toEqual(ids);
    for (const id of ids) {
      expect(surfaces[id].title).toBeTruthy();
      expect(surfaces[id].description).toBeTruthy();
      expect(surfaces[id].tabs.length).toBeGreaterThan(0);
      expect(surfaces[id].tabs[0].id).toBeTruthy();
      expect(surfaces[id].tabs.every((tab) => tab.path.length > 0)).toBe(true);
      expect(new Set(surfaces[id].tabs.map((tab) => tab.id)).size).toBe(surfaces[id].tabs.length);
    }
  });

  it('retains existing registry column and endpoint definitions', () => {
    const activity = surfaces.activity.tabs.find((tab) => tab.id === 'sessions');
    const approvals = surfaces.autonomy.tabs.find((tab) => tab.id === 'approvals');
    const administrators = surfaces.administration.tabs.find((tab) => tab.id === 'users');

    expect(activity?.path).toBe('activity/sessions');
    expect(activity?.statusParam).toBe('status');
    expect(activity?.columns.map((column) => column.key)).toContain('status');
    expect(approvals?.path).toBe('autonomy/approvals');
    expect(administrators?.path).toBe('administration/users');
    expect(administrators?.searchParam).toBe('search');
  });

  it('keeps value formatting for missing, scalar, array and object fields', () => {
    expect(displayValue(null)).toBe('—');
    expect(displayValue(undefined)).toBe('—');
    expect(displayValue('')).toBe('—');
    expect(displayValue(false)).toBe('false');
    expect(displayValue(3)).toBe('3');
    expect(displayValue(['one', 'two'])).toBe('one, two');
    expect(displayValue({ status: 'ready' })).toBe('{"status":"ready"}');
  });

  it('preserves invalid and missing registry date values', () => {
    expect(formatDate(null)).toBe('—');
    expect(formatDate('')).toBe('—');
    expect(formatDate('not-a-timestamp')).toBe('not-a-timestamp');
  });
});
