import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

const mockState = vi.hoisted(() => ({
  activeId: 'conv-1' as string | null,
  selectedModel: 'qwen3.5:4b',
  assistantName: 'Igris',
  modelLoading: false,
  deepResearch: false,
  streamState: {
    conversationId: 'conv-1' as string | null,
    isStreaming: true,
    phase: 'Generating...',
    elapsedMs: 1200,
    activeToolCalls: [],
    content: '',
  },
  queuedMessages: [
    {
      id: 'q1',
      conversationId: 'conv-1',
      content: 'open notepad after this',
      actionMode: 'auto' as const,
      autoSwitch: true,
      deepResearch: false,
      queuedAt: 100,
    },
  ],
}));

vi.mock('../../lib/store', () => ({
  generateId: () => 'gen-id',
  useAppStore: Object.assign(
    (selector: (state: Record<string, unknown>) => unknown) =>
      selector({
        activeId: mockState.activeId,
        selectedModel: mockState.selectedModel,
        assistantName: mockState.assistantName,
        setSelectedModel: vi.fn(),
        streamState: mockState.streamState,
        queuedMessages: mockState.queuedMessages,
        messages: [],
        settings: {
          speechEnabled: false,
          maxTokens: 2048,
          temperature: 0.7,
        },
        createConversation: vi.fn(() => 'conv-1'),
        addMessage: vi.fn(),
        updateLastAssistant: vi.fn(),
        setStreamState: vi.fn(),
        resetStream: vi.fn(),
        enqueueMessage: vi.fn(),
        removeQueuedMessage: vi.fn(),
        modelLoading: mockState.modelLoading,
        deepResearch: mockState.deepResearch,
        setDeepResearch: vi.fn(),
      }),
    {
      getState: () => ({
        ...mockState,
        models: [],
        conversations: [],
        messages: [],
        addLogEntry: vi.fn(),
      }),
    },
  ),
}));

vi.mock('../../hooks/useSpeech', () => ({
  useSpeech: () => ({
    state: 'idle',
    error: null,
    available: false,
    startRecording: vi.fn(),
    stopRecording: vi.fn(),
  }),
}));

vi.mock('../../lib/tts', () => ({
  useTtsStore: Object.assign(
    (selector: (state: Record<string, unknown>) => unknown) =>
      selector({ state: 'idle' }),
    {
      getState: () => ({
        pause: vi.fn(),
        resume: vi.fn(),
        stop: vi.fn(),
        markAutoSpoken: vi.fn(),
      }),
    },
  ),
}));

import { InputArea } from './InputArea';

describe('InputArea queued typing while working', () => {
  it('keeps the textarea editable, renders queued messages, and shows stop control while streaming', () => {
    const html = renderToStaticMarkup(<InputArea />);

    expect(html).toContain('<textarea');
    expect(html).not.toMatch(/<textarea[^>]*disabled/);
    expect(html).toContain('Type next message to queue (sends when output finishes)...');
    expect(html).toContain('to queue');
    expect(html).toContain('Queued');
    expect(html).toContain('open notepad after this');
    expect(html).toContain('Edit queued message');
    expect(html).toContain('Remove queued message');
    expect(html).toContain('Stop current task or reply');
  });

  it('shows a Send button next to queued items once streaming has finished', () => {
    mockState.streamState = {
      ...mockState.streamState,
      isStreaming: false,
    };

    const html = renderToStaticMarkup(<InputArea />);

    expect(html).toContain('Send queued message now');
    expect(html).toContain('Message Igris...');
    expect(html).not.toContain('Shift+Enter for new line');
  });
});
