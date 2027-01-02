import { afterEach, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({ level: 0, cleanup: [] as (() => void)[] }));
vi.mock('react', () => ({
  useRef: <T,>(current: T) => ({ current }),
  useCallback: <T,>(callback: T) => callback,
  useEffect: (effect: () => void | (() => void)) => {
    const cleanup = effect();
    if (cleanup) state.cleanup.push(cleanup);
  },
}));
vi.mock('sonner', () => ({ toast: { info: vi.fn() } }));
vi.mock('../lib/voice-level', () => ({ sampleVoiceLevel: () => state.level }));
vi.mock('../lib/voice-shortcut', () => ({ useVoiceShortcutRequest: (selector: (value: { pending: boolean }) => unknown) => selector({ pending: false }) }));

import { useVoiceCommand } from './useVoiceCommand';

afterEach(() => {
  state.cleanup.splice(0).forEach((cleanup) => cleanup());
  state.level = 0;
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function mountCommand(pauseMs?: number) {
  vi.useFakeTimers();
  vi.stubGlobal('window', { setInterval, clearInterval, addEventListener: vi.fn(), removeEventListener: vi.fn() });
  const start = vi.fn(async () => true);
  const stop = vi.fn(async () => ' What is seven times six? ');
  const submit = vi.fn(async () => {});
  const draft = vi.fn();
  return { command: useVoiceCommand({ pauseMs, unavailable: null, start, stop, submit, draft }), start, stop, submit, draft };
}

it('transcribes and dispatches a spoken command once the speaker pauses', async () => {
  const { command, start, stop, submit } = mountCommand();
  await command.toggle();
  expect(start).toHaveBeenCalledOnce();
  state.level = 0.2;
  await vi.advanceTimersByTimeAsync(500);
  expect(submit).not.toHaveBeenCalled();
  state.level = 0;
  await vi.advanceTimersByTimeAsync(900);
  expect(stop).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(100);
  expect(stop).toHaveBeenCalledWith(false);
  expect(submit).toHaveBeenCalledExactlyOnceWith('What is seven times six?');
});

it('offers a draft for a quiet recording the level meter missed without submitting it', async () => {
  const { command, stop, submit, draft } = mountCommand();
  await command.toggle();
  await vi.advanceTimersByTimeAsync(6000);
  expect(stop).toHaveBeenCalledWith(false);
  expect(draft).toHaveBeenCalledExactlyOnceWith('What is seven times six?');
  expect(submit).not.toHaveBeenCalled();
});

it('ends a short turn at the configured silence boundary', async () => {
  const { command, stop, submit } = mountCommand(450);
  await command.toggle();
  state.level = 0.2;
  await vi.advanceTimersByTimeAsync(500);
  state.level = 0;
  await vi.advanceTimersByTimeAsync(400);
  expect(stop).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(50);
  expect(submit).toHaveBeenCalledOnce();
});
