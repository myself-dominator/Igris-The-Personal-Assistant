import { create } from 'zustand';
import {
  acquireSpeechLease,
  fetchTtsHealth,
  releaseSpeechLease,
  renewSpeechLease,
  synthesizeSpeech,
  type AudioLeaseOwner,
} from './api';
import { toSpeakableText } from './message-text';
import { startElementAnalyser, stopVoiceAnalyser } from './voice-level';

export type TtsState = 'idle' | 'loading' | 'speaking' | 'paused';

const SPEECH_SPEED = 1.35;
const LEASE_RENEW_INTERVAL_MS = 15_000;
const CHAT_LEASE_WAIT_MS = 15_000;
const CHAT_LEASE_RETRY_MS = 350;

function createClientId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `tab-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

const clientId = createClientId();

export function getTtsClientId(): string {
  return clientId;
}

/**
 * Voice output is a single shared resource: one utterance at a time, for the
 * whole app. The state lives in one store rather than per component, because a
 * per-component hook would give every message its own audio element -- two
 * replies would then talk over each other, and autoplay would make that the
 * normal case rather than the exception.
 */
interface TtsStore {
  state: TtsState;
  /** id of the message currently loading or speaking, if any. */
  speakingId: string | null;
  error: string | null;
  /** Message whose read-aloud attempt failed, if any. */
  errorId: string | null;
  /** null until the health probe has answered. */
  available: boolean | null;
  /** Last message spoken by autoplay, so a re-render never repeats it. */
  autoSpokenId: string | null;
  speak: (
    id: string,
    text: string,
    options?: {
      voiceId?: string;
      personal?: boolean;
      owner?: AudioLeaseOwner;
      leaseToken?: string;
      waitForLease?: boolean;
      onComplete?: (played: boolean) => void;
    },
  ) => Promise<void>;
  queueSpeech: (id: string, text: string) => void;
  pause: () => void;
  resume: () => void;
  stop: (id?: string) => void;
  ensureHealth: () => Promise<void>;
  markAutoSpoken: (id: string) => void;
}

// Playback handles are not render state -- keeping them out of the store avoids
// re-rendering every subscriber when an audio element is swapped.
let audio: HTMLAudioElement | null = null;
let objectUrl: string | null = null;
let controller: AbortController | null = null;
let token = 0;
let healthProbe: Promise<void> | null = null;
let queuedText: string[] = [];
let prefetch: Promise<Blob | null> | null = null;
let stoppedId: string | null = null;
let playbackVoice: string | undefined;
let personalPlayback: boolean | undefined;
let playbackOwner: AudioLeaseOwner = 'chat';
let activeLeaseToken: string | null = null;
let borrowedLease = false;
let leaseRenewTimer: ReturnType<typeof setInterval> | null = null;
let unloadBound = false;
let onPlaybackComplete: ((played: boolean) => void) | undefined;
let waitForLease = false;

function stopLeaseRenewal(): void {
  if (leaseRenewTimer !== null) {
    clearInterval(leaseRenewTimer);
    leaseRenewTimer = null;
  }
}

function handlePageUnload(): void {
  stopLeaseRenewal();
  if (activeLeaseToken) {
    const tokenToRelease = activeLeaseToken;
    activeLeaseToken = null;
    borrowedLease = false;
    void releaseSpeechLease(tokenToRelease, { keepalive: true });
  }
}

function bindUnloadListener(): void {
  if (unloadBound || typeof window === 'undefined') return;
  unloadBound = true;
  window.addEventListener('pagehide', handlePageUnload);
  window.addEventListener('beforeunload', handlePageUnload);
}

function unbindUnloadListener(): void {
  if (!unloadBound || typeof window === 'undefined') return;
  unloadBound = false;
  window.removeEventListener('pagehide', handlePageUnload);
  window.removeEventListener('beforeunload', handlePageUnload);
}

function releaseHeldLease(keepalive = false): void {
  stopLeaseRenewal();
  if (!activeLeaseToken) return;
  const tokenToRelease = activeLeaseToken;
  const isBorrowed = borrowedLease;
  activeLeaseToken = null;
  borrowedLease = false;
  if (!isBorrowed) {
    void releaseSpeechLease(tokenToRelease, { keepalive });
  }
}

function startLeaseRenewal(mine: number, leaseToken: string): void {
  stopLeaseRenewal();
  bindUnloadListener();
  leaseRenewTimer = setInterval(() => {
    if (mine !== token || activeLeaseToken !== leaseToken) {
      stopLeaseRenewal();
      return;
    }
    void renewSpeechLease(leaseToken).then((ok) => {
      if (!ok && mine === token && activeLeaseToken === leaseToken) {
        useTtsStore.getState().stop();
      }
    }).catch(() => {
      if (mine === token && activeLeaseToken === leaseToken) {
        useTtsStore.getState().stop();
      }
    });
  }, LEASE_RENEW_INTERVAL_MS);
}

async function ensureLease(mine: number): Promise<boolean> {
  if (activeLeaseToken) {
    startLeaseRenewal(mine, activeLeaseToken);
    return true;
  }
  const lease = await acquireSpeechLease(playbackOwner, clientId);
  if (mine !== token || useTtsStore.getState().state === 'paused') {
    if (lease?.token) void releaseSpeechLease(lease.token, { keepalive: true });
    return false;
  }
  if (lease === undefined) {
    // Legacy server without /v1/tasks/voice/lease; allow single-tab playback.
    return true;
  }
  if (lease === null) {
    return false;
  }
  activeLeaseToken = lease.token;
  borrowedLease = false;
  startLeaseRenewal(mine, lease.token);
  return true;
}

/** Split cumulative streaming text at an early phrase/sentence boundary, then flush the tail. */
export function takeSpeechChunk(text: string, offset: number, finished: boolean): string {
  // Leave unfinished reasoning and fenced code buffered. Ignore punctuation
  // inside completed blocks so it cannot split a block across requests.
  const tail = text.slice(offset);
  const boundaryText = tail.replace(/<think>[\s\S]*?(?:<\/think>|$)|```[\s\S]*?(?:```|$)/gi,
    (block) => ' '.repeat(block.length));
  const boundary = /[.!?]["”')\]]*(?=\s)|\n(?=\S)/.exec(boundaryText);
  // Keep synthesis requests short even when the entire reply arrives at once.
  // Only split at real whitespace outside masked reasoning/code blocks.
  const leading = boundaryText.length - boundaryText.trimStart().length;
  const limit = leading + (offset === 0 ? 38 : 120);
  const earlyClause = /[,;:][""')\]]*(?=\s)/.exec(boundaryText);
  if (earlyClause && earlyClause.index >= leading + 24 && earlyClause.index < limit
    && (!boundary || earlyClause.index < boundary.index)) {
    return tail.slice(0, earlyClause.index + earlyClause[0].length);
  }
  if (boundaryText.trimEnd().length > limit && (!boundary || boundary.index > limit)) {
    for (let index = limit; index > leading + 24; index -= 1) {
      if (/\s/.test(tail[index]) && /\S/.test(boundaryText[index - 1])) {
        return tail.slice(0, index + 1);
      }
    }
  }
  if (boundary) return tail.slice(0, boundary.index + boundary[0].length);

  if (!finished) {
    // Start speech on the first natural clause once enough words have arrived
    // so voice begins alongside streamed text rather than waiting for the full reply.
    const clauseRe = /[,;:—–-]["”')\]]*(?=\s)/g;
    let clauseMatch: RegExpExecArray | null;
    while ((clauseMatch = clauseRe.exec(boundaryText)) !== null) {
      const end = clauseMatch.index + clauseMatch[0].length;
      if (boundaryText.slice(0, end).trim().length >= 24) {
        return tail.slice(0, end);
      }
    }

    // If a long run-on opening streams without punctuation, split at a word
    // boundary once 64+ visible characters are available.
    const leadingSpaces = boundaryText.length - boundaryText.trimStart().length;
    const visibleTrimmed = boundaryText.slice(leadingSpaces).trimEnd();
    if (visibleTrimmed.length >= 64) {
      const windowEnd = Math.min(boundaryText.length, leadingSpaces + 64);
      const splitSlice = boundaryText.slice(0, windowEnd);
      const lastSpace = splitSlice.search(/\s+\S*$/);
      if (lastSpace > leadingSpaces + 24) {
        return tail.slice(0, lastSpace + 1);
      }
    }
    return '';
  }

  return tail.replace(/<think>(?:(?!<\/think>)[\s\S])*$/i, '');
}

function speechSentences(text: string): string[] {
  const sentences: string[] = [];
  let offset = 0;
  for (let chunk = takeSpeechChunk(text, offset, true); chunk; chunk = takeSpeechChunk(text, offset, true)) {
    offset += chunk.length;
    const sentence = toSpeakableText(chunk);
    if (sentence) sentences.push(sentence);
  }
  return sentences;
}

/** Only a stream ending in the active conversation may trigger autoplay. */
export function shouldAutoplayFinishedReply(
  previousStreamingConversationId: string | null,
  activeId: string | null,
  streamIsActive: boolean,
  lastMessage: { id: string; role: string } | undefined,
  autoSpokenId: string | null,
): boolean {
  return previousStreamingConversationId !== null
    && previousStreamingConversationId === activeId
    && !streamIsActive
    && lastMessage !== undefined
    && lastMessage.role === 'assistant'
    && lastMessage.id !== autoSpokenId;
}

function releaseAudio(): void {
  stopVoiceAnalyser();
  if (audio) {
    // Detach first: clearing src re-runs the media load algorithm, which fails
    // on an empty source and dispatches an `error` event. With the handler
    // still attached that surfaces as a bogus "Playback failed" after every
    // successful utterance.
    audio.onended = null;
    audio.onerror = null;
    audio.pause();
    audio.src = '';
    audio = null;
  }
  if (objectUrl) {
    URL.revokeObjectURL(objectUrl);
    objectUrl = null;
  }
}

function teardown(played = false): void {
  releaseAudio();
  releaseHeldLease(true);
  queuedText = [];
  prefetch = null;
  if (controller) {
    controller.abort();
    controller = null;
  }
  playbackVoice = undefined;
  personalPlayback = undefined;
  playbackOwner = 'chat';
  waitForLease = false;
  const complete = onPlaybackComplete;
  onPlaybackComplete = undefined;
  complete?.(played);
}

function prefetchNext(): void {
  if (prefetch || !queuedText.length || !controller) return;
  if (useTtsStore.getState().state === 'paused') return;
  const text = queuedText.shift()!;
  // Attach a rejection handler now since playback may outlast the request.
  prefetch = synthesizeSpeech(text, { voiceId: playbackVoice, personal: personalPlayback, speed: SPEECH_SPEED, signal: controller.signal }).catch(() => null);
}

async function startAudio(el: HTMLAudioElement, mine: number, id: string): Promise<void> {
  let leaseOk = false;
  try {
    leaseOk = await ensureLease(mine);
    const deadline = Date.now() + CHAT_LEASE_WAIT_MS;
    while (!leaseOk && waitForLease && mine === token && audio === el
      && useTtsStore.getState().state !== 'paused' && Date.now() < deadline) {
      await new Promise<void>((resolve) => setTimeout(resolve, CHAT_LEASE_RETRY_MS));
      if (mine !== token || audio !== el || useTtsStore.getState().state === 'paused') return;
      leaseOk = await ensureLease(mine);
    }
  } catch (error) {
    if (mine !== token || audio !== el || useTtsStore.getState().state === 'paused') return;
    teardown();
    useTtsStore.setState({
      state: 'idle', speakingId: null, errorId: id,
      error: error instanceof Error ? error.message : 'Playback failed',
    });
    return;
  }
  if (mine !== token || audio !== el || useTtsStore.getState().state === 'paused') return;
  if (!leaseOk) {
    teardown();
    useTtsStore.setState({
      state: 'idle',
      speakingId: null,
      errorId: id,
      error: 'Another window is currently speaking.',
    });
    return;
  }
  startElementAnalyser(el);
  try {
    await el.play();
  } catch (error) {
    if (mine !== token || audio !== el || useTtsStore.getState().state === 'paused') return;
    teardown();
    useTtsStore.setState({
      state: 'idle', speakingId: null, errorId: id,
      error: error instanceof Error ? error.message : 'Playback failed',
    });
    return;
  }
  if (mine !== token || audio !== el || useTtsStore.getState().state === 'paused') return;
  useTtsStore.setState({ state: 'speaking' });
  prefetchNext();
}

async function playSpeech(id: string, mine: number, request: Promise<Blob | null>): Promise<void> {
  try {
    const blob = await request;
    if (mine !== token) return;
    if (!blob) throw new Error('Speech synthesis failed');

    objectUrl = URL.createObjectURL(blob);
    const el = new Audio(objectUrl);
    audio = el;
    el.onended = () => {
      if (mine !== token || audio !== el || useTtsStore.getState().state === 'paused') return;
      prefetchNext();
      releaseAudio();
      const next = prefetch;
      prefetch = null;
      if (next) {
        useTtsStore.setState({ state: 'loading' });
        void playSpeech(id, mine, next);
        prefetchNext();
      } else {
        teardown(true);
        useTtsStore.setState({ state: 'idle', speakingId: null });
      }
    };
    el.onerror = () => {
      if (mine !== token) return;
      teardown();
      useTtsStore.setState({ state: 'idle', speakingId: null, error: 'Playback failed', errorId: id });
    };

    if (useTtsStore.getState().state !== 'paused') await startAudio(el, mine, id);
  } catch (err) {
    if (mine !== token) return;
    teardown();
    useTtsStore.setState({
      state: 'idle',
      speakingId: null,
      error: err instanceof Error ? err.message : 'Speech synthesis failed',
      errorId: id,
    });
  }
}

export const useTtsStore = create<TtsStore>((set, get) => ({
  state: 'idle',
  speakingId: null,
  error: null,
  errorId: null,
  available: null,
  autoSpokenId: null,

  ensureHealth: () => {
    if (healthProbe) return healthProbe;
    healthProbe = fetchTtsHealth()
      .then((health) => {
        set({ available: health.available });
        if (!health.available) healthProbe = null;
      })
      .catch(() => {
        set({ available: false });
        healthProbe = null;
      });
    return healthProbe;
  },

  markAutoSpoken: (id: string) => set({ autoSpokenId: id }),

  queueSpeech: (id, text) => {
    if (id === stoppedId || get().errorId === id) return;
    if (get().speakingId !== id) {
      void get().speak(id, text, { waitForLease: true });
      return;
    }
    const trimmed = toSpeakableText(text);
    if (!trimmed) return;
    queuedText.push(trimmed);
    prefetchNext();
  },

  speak: async (id: string, text: string, options) => {
    const [first, ...remaining] = speechSentences(text);
    if (!first) {
      options?.onComplete?.(false);
      return;
    }

    // Bump before teardown so a synthesis still in flight is both aborted and
    // fenced off by the token, even if the abort loses the race.
    token += 1;
    const mine = token;
    teardown();
    playbackVoice = options?.voiceId;
    personalPlayback = options?.personal;
    playbackOwner = options?.owner ?? 'chat';
    waitForLease = options?.waitForLease === true;
    if (options?.leaseToken) {
      activeLeaseToken = options.leaseToken;
      borrowedLease = true;
    }
    onPlaybackComplete = options?.onComplete;
    queuedText = remaining;
    set({ state: 'loading', speakingId: id, error: null, errorId: null });

    const ac = new AbortController();
    controller = ac;
    await playSpeech(id, mine, synthesizeSpeech(first, { voiceId: playbackVoice, personal: personalPlayback, speed: SPEECH_SPEED, signal: ac.signal }));
  },

  pause: () => {
    if (get().state === 'idle' || get().state === 'paused') return;
    set({ state: 'paused' });
    stopVoiceAnalyser();
    if (!borrowedLease) {
      releaseHeldLease(false);
    }
    if (audio) {
      audio.pause();
      audio.currentTime = 0;
    }
  },

  resume: () => {
    const { state, speakingId } = get();
    if (state !== 'paused' || !speakingId) return;
    set({ state: 'loading' });
    if (audio) void startAudio(audio, token, speakingId);
  },

  stop: (id?: string) => {
    stoppedId = id ?? get().speakingId ?? stoppedId;
    token += 1;
    teardown();
    set({ state: 'idle', speakingId: null, error: null, errorId: null });
  },
}));

/** Test seam: reset module-level playback handles between cases. */
export function __resetTtsForTests(): void {
  teardown();
  unbindUnloadListener();
  token = 0;
  stoppedId = null;
  healthProbe = null;
  useTtsStore.setState({
    state: 'idle',
    speakingId: null,
    error: null,
    errorId: null,
    available: null,
    autoSpokenId: null,
  });
}
