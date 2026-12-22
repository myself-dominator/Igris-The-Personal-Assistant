import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

class MemoryStorage {
  private store = new Map<string, string>();

  getItem(key: string): string | null {
    return this.store.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    this.store.set(key, String(value));
  }

  removeItem(key: string): void {
    this.store.delete(key);
  }
}

beforeEach(() => {
  vi.resetModules();
  (globalThis as unknown as { localStorage: MemoryStorage }).localStorage =
    new MemoryStorage();
});

afterEach(() => {
  (globalThis as unknown as { localStorage?: MemoryStorage }).localStorage =
    undefined;
});

async function freshStore() {
  return (await import('./store')).useAppStore;
}

describe('queued chat messages in store', () => {
  it('enqueues FIFO, prioritizes matching conversationId when shifting, and removes by id', async () => {
    const store = await freshStore();

    store.getState().enqueueMessage({
      id: 'q1',
      conversationId: 'conv-a',
      content: 'first for A',
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      queuedAt: 1,
    });
    store.getState().enqueueMessage({
      id: 'q2',
      conversationId: 'conv-b',
      content: 'first for B',
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      queuedAt: 2,
    });
    store.getState().enqueueMessage({
      id: 'q3',
      conversationId: 'conv-a',
      content: 'second for A',
      actionMode: 'windows',
      autoSwitch: false,
      deepResearch: false,
      queuedAt: 3,
    });

    expect(store.getState().queuedMessages.map((m) => m.id)).toEqual(['q1', 'q2', 'q3']);

    const shiftedB = store.getState().shiftQueuedMessage('conv-b');
    expect(shiftedB?.id).toBe('q2');
    expect(store.getState().queuedMessages.map((m) => m.id)).toEqual(['q1', 'q3']);

    store.getState().removeQueuedMessage('q3');
    expect(store.getState().queuedMessages.map((m) => m.id)).toEqual(['q1']);

    const fallback = store.getState().shiftQueuedMessage('conv-missing');
    expect(fallback?.id).toBe('q1');
    expect(store.getState().queuedMessages).toEqual([]);
  });

  it('drops queued messages belonging to a deleted conversation', async () => {
    const store = await freshStore();
    const convA = store.getState().createConversation('test-model');
    const convB = store.getState().createConversation('test-model');

    store.getState().enqueueMessage({
      id: 'qa',
      conversationId: convA,
      content: 'queued for A',
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      queuedAt: 1,
    });
    store.getState().enqueueMessage({
      id: 'qb',
      conversationId: convB,
      content: 'queued for B',
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      queuedAt: 2,
    });

    store.getState().deleteConversation(convA);
    expect(store.getState().queuedMessages.map((m) => m.id)).toEqual(['qb']);
  });
});
