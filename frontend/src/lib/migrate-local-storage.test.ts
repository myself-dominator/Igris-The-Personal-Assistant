import { beforeEach, expect, it, vi } from 'vitest';

beforeEach(() => {
  vi.resetModules();
  const saved = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    get length() { return saved.size; },
    key: (index: number) => Array.from(saved.keys())[index] ?? null,
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => saved.set(key, value),
    removeItem: (key: string) => saved.delete(key),
  });
});

it('moves existing conversations and preferences without overwriting newer values', async () => {
  localStorage.setItem('openjarvis-conversations', '{"synthetic":[]}');
  localStorage.setItem('openjarvis-settings', '{"voice":"previous"}');
  localStorage.setItem('igris-settings', '{"voice":"current"}');
  localStorage.setItem('unrelated', 'keep');

  await import('./migrate-local-storage');

  expect(localStorage.getItem('igris-conversations')).toBe('{"synthetic":[]}');
  expect(localStorage.getItem('igris-settings')).toBe('{"voice":"current"}');
  expect(localStorage.getItem('openjarvis-conversations')).toBeNull();
  expect(localStorage.getItem('openjarvis-settings')).toBeNull();
  expect(localStorage.getItem('unrelated')).toBe('keep');
});
