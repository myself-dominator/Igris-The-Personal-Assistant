/**
 * Real-time voice amplitude meter (0..1) driven by Web Audio API AnalyserNode.
 *
 * Updates subscribers via requestAnimationFrame only while an audio source is
 * active, so CSS custom properties can scale/compress the voice visual smoothly
 * without triggering React re-renders.
 */

type LevelListener = (level: number) => void;

const listeners = new Set<LevelListener>();
const elementSourceNodes = new WeakMap<HTMLAudioElement, MediaElementAudioSourceNode>();
let audioCtx: AudioContext | null = null;
let analyser: AnalyserNode | null = null;
let sourceNode: AudioNode | null = null;
let dataArray: Uint8Array<ArrayBuffer> | null = null;
let rafId: number | null = null;
let currentLevel = 0;

/** Compute normalized 0..1 RMS amplitude from 8-bit PCM time-domain samples. */
export function computeVoiceLevelFromSamples(samples: ArrayLike<number>): number {
  if (!samples.length) return 0;
  let sumSq = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const centered = (samples[i] - 128) / 128;
    sumSq += centered * centered;
  }
  const rms = Math.sqrt(sumSq / samples.length);
  const linear = Math.min(1, Math.max(0, (rms - 0.012) * 4.2));
  return Math.pow(linear, 0.72);
}

export function smoothVoiceLevel(prev: number, target: number): number {
  const factor = target > prev ? 0.45 : 0.2;
  const next = prev + (target - prev) * factor;
  return next < 0.004 ? 0 : Math.min(1, next);
}

function emit(level: number): void {
  currentLevel = level;
  for (const listener of listeners) {
    listener(level);
  }
}

function getAudioContext(): AudioContext | null {
  if (typeof window === 'undefined') return null;
  const Ctor =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctor) return null;
  if (!audioCtx || audioCtx.state === 'closed') {
    audioCtx = new Ctor();
  }
  if (audioCtx.state === 'suspended') {
    void audioCtx.resume().catch(() => {});
  }
  return audioCtx;
}

function stopLoop(): void {
  if (rafId !== null && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(rafId);
  }
  rafId = null;
}

function tick(): void {
  if (!analyser || !dataArray) {
    rafId = null;
    return;
  }
  analyser.getByteTimeDomainData(dataArray);
  const raw = computeVoiceLevelFromSamples(dataArray);
  emit(smoothVoiceLevel(currentLevel, raw));
  if (typeof requestAnimationFrame === 'function') {
    rafId = requestAnimationFrame(tick);
  }
}

function startLoop(): void {
  stopLoop();
  if (typeof requestAnimationFrame === 'function') {
    rafId = requestAnimationFrame(tick);
  }
}

function disconnectSource(): void {
  stopLoop();
  if (sourceNode) {
    try {
      sourceNode.disconnect();
    } catch {
      // ignore
    }
    sourceNode = null;
  }
  if (analyser) {
    try {
      analyser.disconnect();
    } catch {
      // ignore
    }
    analyser = null;
  }
  dataArray = null;
  emit(0);
}

/** Attach analyser to a playing HTMLAudioElement (TTS output) and route it to speakers. */
export function startElementAnalyser(el: HTMLAudioElement): void {
  if (typeof HTMLAudioElement === 'undefined' || !(el instanceof HTMLAudioElement)) {
    return;
  }
  let cachedNode: MediaElementAudioSourceNode | undefined;
  let ctx: AudioContext | null = null;
  try {
    disconnectSource();
    ctx = getAudioContext();
    if (!ctx) return;
    // Web Audio forbids calling createMediaElementSource() more than once per
    // HTMLMediaElement; reuse the cached node across pause/resume cycles so
    // audio remains routed to ctx.destination.
    cachedNode = elementSourceNodes.get(el);
    if (!cachedNode) {
      cachedNode = ctx.createMediaElementSource(el);
      elementSourceNodes.set(el, cachedNode);
    }
    const nextAnalyser = ctx.createAnalyser();
    nextAnalyser.fftSize = 256;
    cachedNode.connect(nextAnalyser);
    nextAnalyser.connect(ctx.destination);
    sourceNode = cachedNode;
    analyser = nextAnalyser;
    dataArray = new Uint8Array(new ArrayBuffer(nextAnalyser.fftSize));
    startLoop();
  } catch {
    disconnectSource();
    if (cachedNode && ctx) {
      try {
        cachedNode.connect(ctx.destination);
      } catch {
        // ignore
      }
    }
  }
}

/** Attach analyser to a live microphone MediaStream (without routing to speakers). */
export function startStreamAnalyser(stream: MediaStream): void {
  if (typeof MediaStream === 'undefined' || !(stream instanceof MediaStream)) {
    return;
  }
  try {
    disconnectSource();
    const ctx = getAudioContext();
    if (!ctx) return;
    const node = ctx.createMediaStreamSource(stream);
    const nextAnalyser = ctx.createAnalyser();
    nextAnalyser.fftSize = 256;
    node.connect(nextAnalyser);
    sourceNode = node;
    analyser = nextAnalyser;
    dataArray = new Uint8Array(new ArrayBuffer(nextAnalyser.fftSize));
    startLoop();
  } catch {
    disconnectSource();
  }
}

export function stopVoiceAnalyser(): void {
  disconnectSource();
}

export function getVoiceLevel(): number {
  return currentLevel;
}

export function sampleVoiceLevel(): number {
  if (!analyser || !dataArray) return 0;
  analyser.getByteTimeDomainData(dataArray);
  return computeVoiceLevelFromSamples(dataArray);
}

export function subscribeVoiceLevel(listener: LevelListener): () => void {
  listeners.add(listener);
  listener(currentLevel);
  return () => {
    listeners.delete(listener);
  };
}
