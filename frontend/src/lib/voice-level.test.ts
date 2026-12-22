import { describe, expect, it, vi } from 'vitest';
import {
  computeVoiceLevelFromSamples,
  smoothVoiceLevel,
  startElementAnalyser,
  stopVoiceAnalyser,
} from './voice-level';

describe('voice-level', () => {
  it('returns 0 for silent PCM samples and scales up for louder speech', () => {
    const silence = new Uint8Array(64).fill(128);
    expect(computeVoiceLevelFromSamples(silence)).toBe(0);

    const quiet = new Uint8Array(64).map((_, i) => (i % 2 === 0 ? 136 : 120));
    const loud = new Uint8Array(64).map((_, i) => (i % 2 === 0 ? 190 : 66));

    const quietLevel = computeVoiceLevelFromSamples(quiet);
    const loudLevel = computeVoiceLevelFromSamples(loud);
    expect(quietLevel).toBeGreaterThan(0);
    expect(loudLevel).toBeGreaterThan(quietLevel);
    expect(loudLevel).toBeLessThanOrEqual(1);
  });

  it('attacks quickly on rising volume and decays smoothly when quiet', () => {
    const rose = smoothVoiceLevel(0, 1);
    const decayed = smoothVoiceLevel(rose, 0);
    expect(rose).toBeCloseTo(0.45, 5);
    expect(decayed).toBeCloseTo(0.36, 5);
    expect(smoothVoiceLevel(0.002, 0)).toBe(0);
  });

  it('reuses cached MediaElementAudioSourceNode across pause and resume so audio stays routed', () => {
    class FakeHTMLAudioElement {}
    const createdFor = new Set<object>();
    const connections: Array<{ from: string; to: string }> = [];
    const destination = { kind: 'destination' };

    class FakeAudioContext {
      state = 'running';
      destination = destination;
      resume = vi.fn(async () => {});
      createMediaElementSource(el: object) {
        if (createdFor.has(el)) {
          throw new DOMException('Already connected', 'InvalidStateError');
        }
        createdFor.add(el);
        return {
          kind: 'source',
          connect: vi.fn((target: { kind: string }) => {
            connections.push({ from: 'source', to: target.kind });
          }),
          disconnect: vi.fn(),
        };
      }
      createAnalyser() {
        return {
          kind: 'analyser',
          fftSize: 256,
          connect: vi.fn((target: { kind: string }) => {
            connections.push({ from: 'analyser', to: target.kind });
          }),
          disconnect: vi.fn(),
          getByteTimeDomainData: vi.fn(),
        };
      }
    }

    vi.stubGlobal('HTMLAudioElement', FakeHTMLAudioElement);
    vi.stubGlobal('window', { AudioContext: FakeAudioContext });

    try {
      const el = new FakeHTMLAudioElement() as unknown as HTMLAudioElement;
      startElementAnalyser(el);
      stopVoiceAnalyser();
      connections.length = 0;

      // Second call simulates resume() on the same HTMLAudioElement
      startElementAnalyser(el);

      expect(createdFor.size).toBe(1);
      expect(connections).toEqual([
        { from: 'source', to: 'analyser' },
        { from: 'analyser', to: 'destination' },
      ]);
      stopVoiceAnalyser();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
