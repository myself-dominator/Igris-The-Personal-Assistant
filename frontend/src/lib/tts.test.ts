import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./api', () => ({
  acquireSpeechLease: vi.fn(),
  fetchTtsHealth: vi.fn(),
  releaseSpeechLease: vi.fn(),
  renewSpeechLease: vi.fn(),
  synthesizeSpeech: vi.fn(),
}));

import {
  acquireSpeechLease,
  fetchTtsHealth,
  releaseSpeechLease,
  renewSpeechLease,
  synthesizeSpeech,
} from './api';
import { useTtsStore, __resetTtsForTests, shouldAutoplayFinishedReply, takeSpeechChunk } from './tts';

const synth = vi.mocked(synthesizeSpeech);
const health = vi.mocked(fetchTtsHealth);
const acquireLease = vi.mocked(acquireSpeechLease);
const renewLease = vi.mocked(renewSpeechLease);
const releaseLease = vi.mocked(releaseSpeechLease);

/** Minimal HTMLAudioElement stand-in; jsdom cannot decode or play real audio. */
class FakeAudio {
  static instances: FakeAudio[] = [];
  onended: (() => void) | null = null;
  onerror: (() => void) | null = null;
  src: string;
  currentTime = 0;
  paused = false;
  playCalls = 0;

  constructor(src: string) {
    this.src = src;
    FakeAudio.instances.push(this);
  }

  play(): Promise<void> {
    this.paused = false;
    this.playCalls += 1;
    return Promise.resolve();
  }

  pause(): void {
    this.paused = true;
  }
}

const created: string[] = [];
const revoked: string[] = [];
let urlCounter = 0;

beforeEach(() => {
  vi.stubGlobal('Audio', FakeAudio as unknown as typeof Audio);
  vi.stubGlobal('URL', {
    createObjectURL: () => {
      const url = `blob:fake/${++urlCounter}`;
      created.push(url);
      return url;
    },
    revokeObjectURL: (url: string) => {
      revoked.push(url);
    },
  });

  synth.mockReset();
  health.mockReset();
  acquireLease.mockReset();
  renewLease.mockReset();
  releaseLease.mockReset();
  acquireLease.mockResolvedValue({
    token: 'lease-1',
    owner: 'chat',
    client_id: 'tab-1',
    expires_at: '2026-12-31T12:00:45Z',
    ttl_seconds: 45,
  });
  renewLease.mockResolvedValue(true);
  releaseLease.mockResolvedValue(undefined);

  // Reset the store first: it tears down whatever the previous test left
  // playing, and that teardown revokes a URL. Clearing the ledgers afterwards
  // keeps that bookkeeping out of this test's assertions.
  __resetTtsForTests();
  FakeAudio.instances = [];
  created.length = 0;
  revoked.length = 0;
  urlCounter = 0;
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('shared voice output', () => {
  it('keeps an automatic reply queued while a notification holds the speaker', async () => {
    synth.mockResolvedValue(new Blob(['wav']));
    const lease = await acquireLease('chat', 'test');
    acquireLease.mockResolvedValueOnce(null).mockResolvedValueOnce(lease);

    useTtsStore.getState().queueSpeech('m1', 'A short reply.');
    await vi.waitFor(() => expect(FakeAudio.instances).toHaveLength(1));
    expect(FakeAudio.instances[0].playCalls).toBe(0);

    await vi.waitFor(() => expect(FakeAudio.instances[0].playCalls).toBe(1));
    expect(synth).toHaveBeenCalledTimes(1);
  });

  it('plays one utterance and reports which message owns it', async () => {
    synth.mockResolvedValue(new Blob(['wav']));

    await useTtsStore.getState().speak('m1', 'Hallo');

    expect(FakeAudio.instances).toHaveLength(1);
    expect(FakeAudio.instances[0].playCalls).toBe(1);
    expect(useTtsStore.getState().state).toBe('speaking');
    expect(useTtsStore.getState().speakingId).toBe('m1');
  });

  it('starting a second message stops the first instead of overlapping it', async () => {
    synth.mockResolvedValue(new Blob(['wav']));

    await useTtsStore.getState().speak('m1', 'Erste');
    const first = FakeAudio.instances[0];

    await useTtsStore.getState().speak('m2', 'Zweite');

    expect(first.paused).toBe(true);
    expect(useTtsStore.getState().speakingId).toBe('m2');
    expect(revoked).toContain(created[0]);
  });

  it('aborts a synthesis that is superseded before it resolves', async () => {
    const pending = deferred<Blob>();
    synth.mockReturnValueOnce(pending.promise);
    synth.mockResolvedValueOnce(new Blob(['wav']));

    const firstCall = useTtsStore.getState().speak('m1', 'Erste');
    const signal = synth.mock.calls[0][1]?.signal as AbortSignal;
    expect(signal.aborted).toBe(false);

    await useTtsStore.getState().speak('m2', 'Zweite');
    expect(signal.aborted).toBe(true);

    // The stale response must not start playback or leak its blob URL.
    pending.resolve(new Blob(['stale']));
    await firstCall;

    expect(FakeAudio.instances).toHaveLength(1);
    expect(useTtsStore.getState().speakingId).toBe('m2');
  });

  it('stop() halts playback and revokes the blob URL', async () => {
    synth.mockResolvedValue(new Blob(['wav']));

    await useTtsStore.getState().speak('m1', 'Hallo');
    useTtsStore.getState().stop();

    expect(FakeAudio.instances[0].paused).toBe(true);
    expect(revoked).toEqual(created);
    expect(useTtsStore.getState().state).toBe('idle');
    expect(useTtsStore.getState().speakingId).toBeNull();
  });

  it('resumes at the start of the interrupted sentence without repeating earlier sentences', async () => {
    synth.mockResolvedValue(new Blob(['wav']));
    const tts = useTtsStore.getState();
    await tts.speak('m1', 'First sentence. Second sentence. Third sentence.');
    FakeAudio.instances[0].onended?.();
    await vi.waitFor(() => expect(FakeAudio.instances).toHaveLength(2));
    const second = FakeAudio.instances[1];
    second.currentTime = 1.8;
    tts.pause();
    expect(second.paused).toBe(true);
    expect(second.currentTime).toBe(0);
    expect(useTtsStore.getState().state).toBe('paused');
    tts.resume();
    await vi.waitFor(() => expect(useTtsStore.getState().state).toBe('speaking'));
    expect(second.playCalls).toBe(2);
    expect(FakeAudio.instances[0].playCalls).toBe(1);
    second.onended?.();
    await vi.waitFor(() => expect(FakeAudio.instances).toHaveLength(3));
    expect(synth.mock.calls.map(([text]) => text)).toEqual([
      'First sentence.', 'Second sentence.', 'Third sentence.',
    ]);
  });

  it('waits for Resume when speech is paused during synthesis', async () => {
    const pending = deferred<Blob>();
    synth.mockReturnValueOnce(pending.promise).mockResolvedValue(new Blob(['next']));
    const tts = useTtsStore.getState();
    const starting = tts.speak('m1', 'First sentence.');
    tts.pause();
    tts.queueSpeech('m1', 'Arrived while paused.');
    pending.resolve(new Blob(['first']));
    await starting;
    expect(FakeAudio.instances[0].playCalls).toBe(0);
    expect(useTtsStore.getState().state).toBe('paused');
    tts.resume();
    await vi.waitFor(() => expect(synth).toHaveBeenNthCalledWith(2, 'Arrived while paused.', expect.anything()));
    expect(FakeAudio.instances[0].playCalls).toBe(1);
  });

  it('finishing playback leaves no error behind', async () => {
    synth.mockResolvedValue(new Blob(['wav']));

    await useTtsStore.getState().speak('m1', 'Hallo');
    const el = FakeAudio.instances[0];

    el.onended?.();
    // Clearing src fires a media error; the handler must already be detached.
    el.onerror?.();

    expect(useTtsStore.getState().error).toBeNull();
    expect(useTtsStore.getState().state).toBe('idle');
    expect(revoked).toEqual(created);
  });

  it('surfaces a synthesis failure', async () => {
    synth.mockRejectedValue(new Error('No text-to-speech backend available'));

    await useTtsStore.getState().speak('m1', 'Hallo');

    expect(useTtsStore.getState().error).toBe('No text-to-speech backend available');
    expect(useTtsStore.getState().errorId).toBe('m1');
    expect(useTtsStore.getState().state).toBe('idle');
  });

  it('ignores empty text', async () => {
    await useTtsStore.getState().speak('m1', '   ');
    expect(synth).not.toHaveBeenCalled();
  });

  it('probes the backend once no matter how many callers ask', () => {
    health.mockResolvedValue({ available: true });

    useTtsStore.getState().ensureHealth();
    useTtsStore.getState().ensureHealth();
    useTtsStore.getState().ensureHealth();

    expect(health).toHaveBeenCalledTimes(1);
  });

  it('shares a pending health probe so autoplay can wait for model loading', async () => {
    const pending = deferred<{ available: boolean }>();
    health.mockReturnValue(pending.promise);

    const first = useTtsStore.getState().ensureHealth();
    const second = useTtsStore.getState().ensureHealth();
    expect(second).toBe(first);
    expect(health).toHaveBeenCalledTimes(1);

    pending.resolve({ available: true });
    await first;
    expect(useTtsStore.getState().available).toBe(true);
  });

  it('retries health after an unavailable response', async () => {
    health.mockResolvedValueOnce({ available: false });
    health.mockResolvedValueOnce({ available: true });

    await useTtsStore.getState().ensureHealth();
    expect(useTtsStore.getState().available).toBe(false);
    await useTtsStore.getState().ensureHealth();

    expect(health).toHaveBeenCalledTimes(2);
    expect(useTtsStore.getState().available).toBe(true);
  });

  it('retries health after a network error', async () => {
    health.mockRejectedValueOnce(new Error('offline'));
    health.mockResolvedValueOnce({ available: true });

    await useTtsStore.getState().ensureHealth();
    expect(useTtsStore.getState().available).toBe(false);
    await useTtsStore.getState().ensureHealth();

    expect(health).toHaveBeenCalledTimes(2);
    expect(useTtsStore.getState().available).toBe(true);
  });
});

describe('autoplay gating', () => {
  it('starts completed long replies with a short phrase instead of synthesizing the whole sentence', () => {
    const text = 'The assistant can read this long explanation while the remaining words continue to be prepared for speech without delaying the text on screen.';
    const first = takeSpeechChunk(text, 0, true);
    expect(first.length).toBeLessThanOrEqual(49);
    expect(first.length).toBeGreaterThan(24);
    let assembled = '';
    while (assembled.length < text.length) {
      const chunk = takeSpeechChunk(text, assembled.length, true);
      expect(chunk.length).toBeGreaterThan(0);
      assembled += chunk;
    }
    expect(assembled).toBe(text);
  });
  it('speaks complete sentences before the text reply finishes and flushes the remainder', () => {
    const text = 'First sentence. The reply continues';
    const first = takeSpeechChunk(text, 0, false);
    expect(first).toBe('First sentence.');
    expect(takeSpeechChunk(text, first.length, false)).toBe('');
    expect(takeSpeechChunk(text, first.length, true)).toBe(' The reply continues');
  });

  it('keeps reasoning and fenced code intact across speech boundaries', () => {
    expect(takeSpeechChunk('<think>Internal sentence. Still reasoning', 0, false)).toBe('');
    expect(takeSpeechChunk('```js\nfoo();\n', 0, false)).toBe('');
    const text = '<think>Internal sentence. </think>Answer. More';
    expect(takeSpeechChunk(text, 0, false)).toBe('<think>Internal sentence. </think>Answer.');
  });

  it('prefetches the next chunk, plays it in order and stops pending audio', async () => {
    const second = deferred<Blob>();
    synth.mockResolvedValueOnce(new Blob(['first'])).mockReturnValueOnce(second.promise);
    const tts = useTtsStore.getState();
    await tts.speak('reply', 'First sentence.');
    tts.queueSpeech('reply', 'Second sentence.');
    expect(synth).toHaveBeenCalledTimes(2);
    expect(synth).toHaveBeenNthCalledWith(1, 'First sentence.', expect.objectContaining({ speed: 1.35 }));
    expect(synth).toHaveBeenNthCalledWith(2, 'Second sentence.', expect.objectContaining({ speed: 1.35 }));
    expect(FakeAudio.instances).toHaveLength(1);
    FakeAudio.instances[0].onended?.();
    second.resolve(new Blob(['second']));
    await vi.waitFor(() => expect(FakeAudio.instances).toHaveLength(2));
    tts.stop();
    tts.queueSpeech('reply', 'Late sentence.');
    expect(FakeAudio.instances[1].paused).toBe(true);
    expect(synth).toHaveBeenCalledTimes(2);
  });
  it('stays silent when a finished conversation is merely restored', () => {
    expect(
      shouldAutoplayFinishedReply(null, 'chat-1', false, { role: 'assistant', id: 'old' }, null),
    ).toBe(false);
  });

  it('speaks when a stream finishes', () => {
    expect(
      shouldAutoplayFinishedReply('chat-1', 'chat-1', false, { role: 'assistant', id: 'fresh' }, null),
    ).toBe(true);
  });

  it('stays silent while the reply is still streaming', () => {
    expect(
      shouldAutoplayFinishedReply('chat-1', 'chat-1', true, { role: 'assistant', id: 'fresh' }, null),
    ).toBe(false);
  });

  it('never repeats a message it already spoke', () => {
    expect(
      shouldAutoplayFinishedReply('chat-1', 'chat-1', false, { role: 'assistant', id: 'fresh' }, 'fresh'),
    ).toBe(false);
  });

  it('ignores a trailing user message', () => {
    expect(
      shouldAutoplayFinishedReply('chat-1', 'chat-1', false, { role: 'user', id: 'u1' }, null),
    ).toBe(false);
  });

  it('does not speak an old reply when the user switches conversations mid-stream', () => {
    expect(
      shouldAutoplayFinishedReply('chat-1', 'chat-2', true, { role: 'assistant', id: 'old' }, null),
    ).toBe(false);
  });

  it('speaks early clauses and long unpunctuated runs before the reply ends', () => {
    const clauseText = 'Here are the latest news headlines: stocks rose sharply today';
    const first = takeSpeechChunk(clauseText, 0, false);
    expect(first).toBe('Here are the latest news headlines:');

    const longUnpunctuated =
      'Opening Desktop folder and reading every requested document carefully before sending';
    const earlyRun = takeSpeechChunk(longUnpunctuated, 0, false);
    expect(earlyRun.length).toBeGreaterThan(24);
    expect(earlyRun.length).toBeLessThan(longUnpunctuated.length);
    expect(earlyRun.endsWith(' ')).toBe(true);
  });

  it('prefetches queued chunks concurrently even before the first chunk finishes synthesizing', async () => {
    const first = deferred<Blob>();
    const second = deferred<Blob>();
    synth.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const tts = useTtsStore.getState();

    const p1 = tts.speak('m-concurrent', 'First opening clause:');
    tts.queueSpeech('m-concurrent', 'second clause follows.');

    expect(synth).toHaveBeenCalledTimes(2);
    expect(synth).toHaveBeenNthCalledWith(1, 'First opening clause:', expect.anything());
    expect(synth).toHaveBeenNthCalledWith(2, 'second clause follows.', expect.anything());

    first.resolve(new Blob(['a']));
    await p1;
    FakeAudio.instances[0].onended?.();
    second.resolve(new Blob(['b']));
    await vi.waitFor(() => expect(FakeAudio.instances).toHaveLength(2));
  });

  it('prevents queueSpeech from restarting voice after stop(id) is called', async () => {
    const tts = useTtsStore.getState();
    tts.markAutoSpoken('interrupted-msg');
    tts.stop('interrupted-msg');
    tts.queueSpeech('interrupted-msg', 'Remaining streamed sentence.');
    expect(synth).not.toHaveBeenCalled();
    expect(useTtsStore.getState().state).toBe('idle');
    expect(useTtsStore.getState().autoSpokenId).toBe('interrupted-msg');
  });

  it('blocks overlapping playback on 409 lease conflict while keeping synthesis independent', async () => {
    acquireLease.mockResolvedValueOnce(null);
    synth.mockResolvedValueOnce(new Blob(['wav']));
    const complete = vi.fn();

    await useTtsStore.getState().speak('busy-msg', 'Hello there.', { onComplete: complete });

    expect(synth).toHaveBeenCalledTimes(1);
    expect(FakeAudio.instances[0].playCalls).toBe(0);
    expect(useTtsStore.getState().state).toBe('idle');
    expect(useTtsStore.getState().error).toBe('Another window is currently speaking.');
    expect(complete).toHaveBeenCalledWith(false);
  });

  it('releases the acquired lease on stop, pause, completion, and pagehide', async () => {
    synth.mockResolvedValue(new Blob(['wav']));

    await useTtsStore.getState().speak('m-stop', 'First sentence.');
    expect(acquireLease).toHaveBeenCalledTimes(1);
    useTtsStore.getState().stop();
    expect(releaseLease).toHaveBeenCalledWith('lease-1', { keepalive: true });

    releaseLease.mockClear();
    acquireLease.mockResolvedValueOnce({
      token: 'lease-2',
      owner: 'chat',
      client_id: 'tab-1',
      expires_at: '2026-12-31T12:00:45Z',
      ttl_seconds: 45,
    });
    await useTtsStore.getState().speak('m-pause', 'Second sentence.');
    useTtsStore.getState().pause();
    expect(releaseLease).toHaveBeenCalledWith('lease-2', { keepalive: false });

    const listeners = new Map<string, Set<() => void>>();
    const fakeWindow = {
      addEventListener: (event: string, fn: () => void) => {
        if (!listeners.has(event)) listeners.set(event, new Set());
        listeners.get(event)!.add(fn);
      },
      removeEventListener: (event: string, fn: () => void) => {
        listeners.get(event)?.delete(fn);
      },
      dispatch: (event: string) => {
        for (const fn of listeners.get(event) ?? []) fn();
      },
    };
    vi.stubGlobal('window', fakeWindow);
    releaseLease.mockClear();
    acquireLease.mockResolvedValueOnce({
      token: 'lease-3',
      owner: 'chat',
      client_id: 'tab-1',
      expires_at: '2026-12-31T12:00:45Z',
      ttl_seconds: 45,
    });
    await useTtsStore.getState().speak('m-unload', 'Third sentence.');
    fakeWindow.dispatch('pagehide');
    expect(releaseLease).toHaveBeenCalledWith('lease-3', { keepalive: true });
    __resetTtsForTests();
  });

  it('renews an active lease periodically and stops playback if renewal fails', async () => {
    vi.useFakeTimers();
    try {
      synth.mockResolvedValue(new Blob(['wav']));
      renewLease.mockResolvedValueOnce(true).mockResolvedValueOnce(false);
      await useTtsStore.getState().speak('m-renew', 'Long spoken reply.');
      expect(useTtsStore.getState().state).toBe('speaking');

      await vi.advanceTimersByTimeAsync(15_000);
      expect(renewLease).toHaveBeenCalledTimes(1);
      expect(useTtsStore.getState().state).toBe('speaking');

      await vi.advanceTimersByTimeAsync(15_000);
      expect(renewLease).toHaveBeenCalledTimes(2);
      expect(useTtsStore.getState().state).toBe('idle');
    } finally {
      vi.useRealTimers();
    }
  });

  it('reuses a caller-borrowed notification lease without double-acquiring or premature release', async () => {
    synth.mockResolvedValue(new Blob(['wav']));
    await useTtsStore.getState().speak('notif-1', 'Alert text.', {
      owner: 'notification',
      leaseToken: 'notif-lease',
      personal: true,
    });
    expect(acquireLease).not.toHaveBeenCalled();
    FakeAudio.instances[0].onended?.();
    expect(releaseLease).not.toHaveBeenCalled();
  });
});
