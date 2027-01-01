import { afterEach, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({
  claim: vi.fn(),
  speak: vi.fn(),
  cleanup: undefined as (() => void) | undefined,
}));

vi.mock('react', () => ({ useEffect: (effect: () => () => void) => { state.cleanup = effect(); } }));
vi.mock('sonner', () => ({ toast: { info: vi.fn() } }));
vi.mock('../lib/api', () => ({ claimIdleCheckIn: state.claim, getBase: () => '', isTauri: () => false }));
vi.mock('../lib/store', () => ({ useAppStore: { getState: () => ({
  settings: { voiceOutputEnabled: true }, streamState: { isStreaming: false }, queuedMessages: [],
}) } }));
vi.mock('../lib/tts', () => ({ useTtsStore: { getState: () => ({
  available: true, state: 'idle', speak: state.speak,
}) } }));
vi.mock('./useSpeech', () => ({ useSpeechStatusStore: { getState: () => ({ state: 'idle' }) } }));

import { useIdleCheckIn } from './useIdleCheckIn';

afterEach(() => {
  state.cleanup?.();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it('checks in from a hidden, unfocused tab after playback ends', async () => {
  vi.useFakeTimers({ toFake: ['performance', 'setInterval', 'clearInterval'] });
  const media = { paused: false, ended: false };
  vi.stubGlobal('window', {
    location: new URL('http://localhost:5173'), setInterval, clearInterval,
  });
  vi.stubGlobal('document', {
    visibilityState: 'hidden', hasFocus: () => false,
    addEventListener: vi.fn(), removeEventListener: vi.fn(), querySelectorAll: () => [media],
  });
  vi.stubGlobal('navigator', {});
  state.claim.mockResolvedValue({ text: 'Can I help with anything?', voice_id: '' });

  useIdleCheckIn();
  await vi.advanceTimersByTimeAsync(16 * 60 * 1000);
  expect(state.claim).not.toHaveBeenCalled();

  media.paused = true;
  await vi.advanceTimersByTimeAsync(2 * 60 * 1000);
  expect(state.claim).toHaveBeenCalledOnce();
  expect(state.speak).toHaveBeenCalledWith('personal-idle-check-in', 'Can I help with anything?', {
    owner: 'check_in', personal: true, voiceId: undefined,
  });
});
