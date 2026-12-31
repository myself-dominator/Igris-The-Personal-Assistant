import type { ChatMessage, Conversation } from '../types';
import { apiFetch, getBase, isTauri } from './api';

const URL_PATH = '/v1/chat-history';
const HISTORY_DELETE_KEY = 'igris-pending-chat-deletions';

export interface HistoryChange {
  id: string;
  revision: number;
  conversation: Conversation | null;
}

interface HistoryPage {
  changes: HistoryChange[];
  more: boolean;
  assistant_name: string;
}

type PendingPatch = { conversation: Conversation; turns: Map<string, ChatMessage> };

class HistoryError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

function localServer(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    const base = new URL(getBase() || window.location.origin);
    return ['localhost', '127.0.0.1', '[::1]'].includes(base.hostname);
  } catch {
    return false;
  }
}

async function request<T>(path = '', options?: RequestInit): Promise<T> {
  if (!localServer()) throw new Error('Open the local Igris app to use shared history.');
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 12_000);
  let response: Response;
  try {
    response = await apiFetch(URL_PATH + path, {
      ...options,
      headers: {
        'X-Igris-Client': isTauri() ? 'desktop' : 'web',
        'Content-Type': 'application/json',
      },
      cache: 'no-store',
      signal: controller.signal,
    });
  } finally {
    clearTimeout(timeout);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new HistoryError(response.status, typeof body.detail === 'string' ? body.detail : 'Igris could not sync local chat history.');
  }
  return response.json() as Promise<T>;
}

export function isAssistantRename(text: string): boolean {
  return /^(?:(?:hey\s+)?igris[, ]+)?(?:please )?(?:rename (?:yourself|igris)|change (?:your|igris(?:'s)?) name|set (?:your|the assistant's) name)\s+to\s+[^\r\n]+$/i.test(text);
}

export async function renameAssistant(text: string): Promise<string> {
  const reply = await request<{ assistant_name: string }>('/profile/rename', {
    method: 'POST',
    body: JSON.stringify({ text }),
  });
  return reply.assistant_name;
}

function pendingDeletions(): Set<string> {
  try {
    return new Set(JSON.parse(localStorage.getItem(HISTORY_DELETE_KEY) || '[]'));
  } catch {
    return new Set();
  }
}

function rememberDeletion(id: string, keep: boolean) {
  const ids = pendingDeletions();
  if (keep) ids.add(id);
  else ids.delete(id);
  try {
    localStorage.setItem(HISTORY_DELETE_KEY, JSON.stringify([...ids]));
  } catch {
    // The in-memory deletion will still run when browser storage is full.
  }
}

export function createChatSync(
  snapshot: () => Conversation[],
  apply: (changes: HistoryChange[], assistantName: string) => void,
) {
  let cursor = 0;
  let imported = false;
  let enabled = false;
  let syncing: Promise<void> | undefined;
  let runAgain = false;
  const writes = new Map<string, PendingPatch>();
  const imports = new Map<string, Conversation>();
  const deletions = new Set<string>();

  const write = (conversation: Conversation, messages: ChatMessage[], importOnly: boolean) =>
    request('/' + encodeURIComponent(conversation.id), {
      method: 'PUT',
      body: JSON.stringify({
        ...conversation,
        messages: messages.filter(turn => turn.role === 'user' || turn.content !== '').map(
          ({ audio: _audio, ...turn }) => turn,
        ),
        import_only: importOnly,
      }),
    });

  async function writeIfSupported(conversation: Conversation, messages: ChatMessage[], importOnly: boolean) {
    try {
      await write(conversation, messages, importOnly);
    } catch (error) {
      if (!(error instanceof HistoryError) || ![413, 422].includes(error.status)) throw error;
      // Unshareable legacy records remain in the original browser profile.
    }
  }

  async function run() {
    if (!localServer()) return;
    if (!enabled) {
      const profile = await request<HistoryPage>('?after=' + Number.MAX_SAFE_INTEGER);
      enabled = true;
      apply([], profile.assistant_name);
    }
    for (const id of pendingDeletions()) deletions.add(id);
    for (const id of deletions) {
      await request('/' + encodeURIComponent(id), { method: 'DELETE' });
      deletions.delete(id);
      rememberDeletion(id, false);
    }
    for (const [id, patch] of writes) {
      await writeIfSupported(patch.conversation, [...patch.turns.values()], false);
      if (writes.get(id) === patch) writes.delete(id);
    }
    for (const [id, conversation] of imports) {
      await writeIfSupported(conversation, conversation.messages, true);
      if (imports.get(id) === conversation) imports.delete(id);
    }
    if (!imported) {
      for (const conversation of snapshot()) {
        if (conversation.messages.length && !deletions.has(conversation.id)) {
          await writeIfSupported(conversation, conversation.messages, true);
        }
      }
      imported = true;
    }
    let page: HistoryPage;
    do {
      page = await request<HistoryPage>('?after=' + cursor);
      apply(page.changes, page.assistant_name);
      cursor = page.changes[page.changes.length - 1]?.revision ?? cursor;
    } while (page.more);
  }

  async function flush() {
    do {
      runAgain = false;
      await run();
    } while (runAgain);
  }

  function refresh(): Promise<void> {
    if (syncing) {
      runAgain = true;
    } else {
      syncing = flush().catch(() => {}).finally(() => { syncing = undefined; });
    }
    return syncing;
  }

  function scheduleWrite() {
    if (!enabled) return;
    void refresh();
  }

  return {
    refresh,
    save(conversation: Conversation, messages: ChatMessage[]) {
      if (!localServer()) return;
      const previous = writes.get(conversation.id);
      const turns = new Map(previous?.turns);
      for (const message of messages) turns.set(message.id, message);
      writes.set(conversation.id, { conversation, turns });
      scheduleWrite();
    },
    importHistory(conversation: Conversation) {
      if (!localServer()) return;
      imports.set(conversation.id, conversation);
      scheduleWrite();
    },
    remove(id: string) {
      writes.delete(id);
      imports.delete(id);
      if (!localServer()) return;
      deletions.add(id);
      rememberDeletion(id, true);
      scheduleWrite();
    },
    async clear() {
      if (localServer()) {
        await syncing;
        await request('', { method: 'DELETE' });
      }
      writes.clear();
      imports.clear();
      deletions.clear();
    },
  };
}
