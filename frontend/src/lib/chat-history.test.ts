import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Conversation } from '../types';
import { createChatSync, isAssistantRename, renameAssistant, type HistoryChange } from './chat-history';
import { apiFetch, getBase } from './api';

vi.mock('./api', () => ({ apiFetch: vi.fn(), getBase: vi.fn(), isTauri: () => false }));

const conversation: Conversation = {
  id: 'legacy', title: 'Legacy chat', createdAt: 1, updatedAt: 2, model: 'demo',
  messages: [
    { id: 'q', content: 'Sample prompt', role: 'user', timestamp: 1 },
    { id: 'a', content: 'Sample reply', role: 'assistant', timestamp: 2, audio: { url: 'blob:local' } },
  ],
};

beforeEach(() => {
  vi.mocked(getBase).mockReturnValue('');
  vi.stubGlobal('window', { location: { origin: 'http://127.0.0.1:8000' } });
  vi.stubGlobal('localStorage', { getItem: () => '[]', setItem: vi.fn() });
});

afterEach(() => {
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

describe('local conversation sync and profile', () => {
  it('imports a legacy chat once and exposes it to a fresh client', async () => {
    let row: HistoryChange | undefined;
    let imports = 0;
    vi.mocked(apiFetch).mockImplementation(async (path, init) => {
      if (init?.method === 'PUT') {
        const patch = JSON.parse(String(init.body));
        expect(patch.import_only).toBe(true);
        expect(patch.messages[1].audio).toBeUndefined();
        row = { id: 'legacy', revision: 1, conversation };
        imports += 1;
        return Response.json({ saved: true });
      }
      const after = Number(new URL(path, 'http://localhost').searchParams.get('after'));
      return Response.json({ changes: row && after < 1 ? [row] : [], more: false, assistant_name: 'Igris' });
    });
    const existing = createChatSync(() => [conversation], vi.fn());
    const receive = vi.fn();
    const fresh = createChatSync(() => [], receive);
    await existing.refresh();
    await existing.refresh();
    await fresh.refresh();

    expect(imports).toBe(1);
    expect(receive).toHaveBeenLastCalledWith([row], 'Igris');
  });

  it('flushes a write queued while a history response is still in flight', async () => {
    let release!: () => void;
    let notify!: () => void;
    const inFlight = new Promise<void>(resolve => { release = resolve; });
    const entered = new Promise<void>(resolve => { notify = resolve; });
    let queries = 0;
    const writes: string[] = [];
    vi.mocked(apiFetch).mockImplementation(async (_path, init) => {
      if (init?.method === 'PUT') {
        const patch = JSON.parse(String(init.body));
        writes.push(patch.messages[0].id);
        return Response.json({ saved: true });
      }
      if (++queries === 2) {
        notify();
        await inFlight;
      }
      return Response.json({ changes: [], more: false, assistant_name: 'Igris' });
    });

    const sync = createChatSync(() => [], vi.fn());
    const running = sync.refresh();
    await entered;
    sync.save(conversation, [conversation.messages[0]]);
    release();
    await running;
    expect(writes).toEqual(['q']);
  });

  it('sends explicit rename requests to the local backend only', async () => {
    expect(isAssistantRename('Rename yourself to Nova')).toBe(true);
    expect(isAssistantRename('How do I rename yourself to Nova?')).toBe(false);
    vi.mocked(apiFetch).mockResolvedValue(Response.json({ assistant_name: 'Nova' }));
    await expect(renameAssistant('Rename yourself to Nova')).resolves.toBe('Nova');

    vi.mocked(getBase).mockReturnValue('https://remote.invalid');
    await expect(renameAssistant('Rename yourself to Nova')).rejects.toThrow('local Igris');
    expect(apiFetch).toHaveBeenCalledTimes(1);
  });
});
