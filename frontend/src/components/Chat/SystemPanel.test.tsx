import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';
import type { ManagedAgent } from '../../lib/api';

const mockVoice = vi.hoisted(() => ({
  streaming: true,
  ttsState: 'idle' as 'idle' | 'loading' | 'speaking' | 'paused',
  speechState: 'idle' as 'idle' | 'recording' | 'transcribing',
  stop: vi.fn(),
  setSelectedAgentId: vi.fn(),
}));

vi.mock('../../lib/store', () => ({
  useAppStore: (selector: (state: unknown) => unknown) =>
    selector({
      savings: {
        total_calls: 4,
        total_prompt_tokens: 400,
        total_completion_tokens: 1200,
        total_tokens: 1600,
        local_cost: 0,
        per_provider: [],
      },
      toggleSystemPanel: vi.fn(),
      setSelectedAgentId: mockVoice.setSelectedAgentId,
      liveEnergy: { power_w: 18.4, energy_j: 4200, duration_s: 3 },
      messages: [
        {
          id: 'm1',
          role: 'assistant',
          content: 'Hi',
          timestamp: 1,
          telemetry: {
            engine: 'ollama',
            model_id: 'qwen3-vl:4b-instruct',
            tokens_per_sec: 48.2,
            total_ms: 2400,
          },
        },
      ],
      streamState: { isStreaming: mockVoice.streaming, phase: 'Auto-routed: Notepad → Windows Operator · hermes3:8b...', elapsedMs: 3000 },
    }),
}));

vi.mock('../../lib/tts', () => ({
  useTtsStore: (selector: (state: unknown) => unknown) =>
    selector({
      state: mockVoice.ttsState,
      stop: mockVoice.stop,
    }),
}));

vi.mock('../../hooks/useSpeech', () => ({
  useSpeechStatusStore: (selector: (state: unknown) => unknown) =>
    selector({
      state: mockVoice.speechState,
    }),
}));

import { SystemPanel, deriveLiveRunningAgents, formatSessionUptime, shouldUpdateSavings } from './SystemPanel';

describe('SystemPanel', () => {
  it('renders total tokens used, session uptime, live running agents, energy, and clock without output tokens, throughput tok/s, latency, cost comparison, or leaderboard', () => {
    mockVoice.ttsState = 'idle';
    mockVoice.speechState = 'idle';
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <SystemPanel />
      </MemoryRouter>,
    );

    expect(html).not.toContain('qwen3-vl:4b-instruct');
    expect(html).not.toContain('Engine: ollama');
    expect(html).not.toContain('Manage');
    expect(html).toContain('Streaming');
    expect(html).not.toContain('Requests');
    expect(html).toContain('Total Tokens Used');
    expect(html).toContain('1.6K');
    expect(html).toContain('Session Uptime');
    expect(html).toContain('Running Live');
    expect(html).toContain('Windows Operator');
    expect(html).toContain('Open preview for Windows Operator');
    expect(html).toContain('1 active');
    expect(html.indexOf('Device')).toBeLessThan(html.indexOf('Running Live'));
    expect(html.indexOf('Running Live')).toBeLessThan(html.indexOf('Digital clock showing'));
    expect(html).not.toContain('Output Tokens');
    expect(html).not.toContain('Throughput');
    expect(html).not.toContain('tok/s');
    expect(html).not.toContain('Latency');
    expect(html).toContain('18.4');
    expect(html).not.toContain('Analog clock showing');
    expect(html).toContain('Digital clock showing');
    expect(html).not.toContain('overflow-y-auto');
    expect(html).not.toContain('Cost Comparison');
    expect(html).not.toContain('Leaderboard');
    expect(html).toContain('aria-label="Voice activity"');
    expect(html).toContain('Working');
    expect(html).toContain('data-workload="working"');
    expect(html.indexOf('Voice activity')).toBeLessThan(html.indexOf('Session'));
    expect(formatSessionUptime(65_000)).toBe('01:05');
    expect(formatSessionUptime(3_665_000)).toBe('1:01:05');
  });

  it('restores the analog clock after work finishes', () => {
    mockVoice.streaming = false;
    try {
      const html = renderToStaticMarkup(<MemoryRouter><SystemPanel /></MemoryRouter>);
      expect(html).toContain('Analog clock showing');
      expect(html).not.toContain('Running Live');
      expect(html).toContain('data-busy="false"');
    } finally {
      mockVoice.streaming = true;
    }
  });

  it('derives only running live agents and excludes idle or archived agents', () => {
    const sampleAgents = [
      { id: '1', name: 'Browser Operator', agent_type: 'orchestrator', status: 'running', current_activity: 'Checking Gmail', config: {}, summary_memory: '', created_at: 0, updated_at: 0 },
      { id: '2', name: 'Idle Assistant', agent_type: 'deep_research', status: 'idle', config: {}, summary_memory: '', created_at: 0, updated_at: 0 },
    ] as ManagedAgent[];

    const live = deriveLiveRunningAgents(sampleAgents, { isStreaming: false });
    expect(live).toHaveLength(1);
    expect(live[0].name).toBe('Browser Operator');
    expect(live[0].managedAgentId).toBe('1');
    expect(live[0].activity).toBe('Checking Gmail');

    const streamMatched = deriveLiveRunningAgents(
      [{ ...sampleAgents[0], status: 'idle', config: { browser_preview: true } }],
      { isStreaming: true, phase: 'Auto-routed: YouTube → Browser Operator · hermes3:8b' },
    );
    expect(streamMatched[0].managedAgentId).toBe('1');

    expect(deriveLiveRunningAgents([{ ...sampleAgents[1] }], { isStreaming: false })).toEqual([]);
  });

  it('shows voice animation above Session when TTS is speaking or mic is recording', () => {
    mockVoice.ttsState = 'speaking';
    mockVoice.speechState = 'idle';
    const speakingHtml = renderToStaticMarkup(
      <MemoryRouter>
        <SystemPanel />
      </MemoryRouter>,
    );
    expect(speakingHtml).toContain('aria-label="Voice activity"');
    expect(speakingHtml).toContain('Speaking');
    expect(speakingHtml).toContain('siri-aura-halo');
    expect(speakingHtml).toContain('jarvis-star-logo');
    expect(speakingHtml).not.toContain('siri-orb');
    expect(speakingHtml.indexOf('Voice activity')).toBeLessThan(speakingHtml.indexOf('Session'));

    mockVoice.ttsState = 'idle';
    mockVoice.speechState = 'recording';
    const recordingHtml = renderToStaticMarkup(
      <MemoryRouter>
        <SystemPanel />
      </MemoryRouter>,
    );
    expect(recordingHtml).toContain('Listening…');
    expect(recordingHtml).toContain('siri-aura-halo--recording');
    expect(recordingHtml).toContain('jarvis-star-logo--recording');
  });

  it('ignores unchanged savings snapshots to avoid fetch-store loops', () => {
    expect(shouldUpdateSavings(null, { total_tokens: 0, total_calls: 0 })).toBe(true);
    expect(shouldUpdateSavings({ total_tokens: 1600, total_calls: 4 }, { total_tokens: 1600, total_calls: 4 })).toBe(false);
    expect(shouldUpdateSavings({ total_tokens: 1600, total_calls: 4 }, { total_tokens: 1500, total_calls: 4 })).toBe(false);
    expect(shouldUpdateSavings({ total_tokens: 1600, total_calls: 4 }, { total_tokens: 1600, total_calls: 5 })).toBe(true);
    expect(shouldUpdateSavings({ total_tokens: 1600, total_calls: 4 }, { total_tokens: 1700, total_calls: 4 })).toBe(true);
    expect(shouldUpdateSavings({ total_tokens: 1600, total_calls: 4 }, null)).toBe(false);
  });
});
