import { useState, useEffect, useCallback, useRef } from 'react';
import { useNavigate } from 'react-router';
import {
  Zap,
  Activity,
  Thermometer,
  Gauge,
  Clock,
  Volume2,
  Mic,
  Square,
  X,
  ChevronRight,
} from 'lucide-react';
import { useAppStore } from '../../lib/store';
import { useTtsStore } from '../../lib/tts';
import { useSpeechStatusStore } from '../../hooks/useSpeech';
import { subscribeVoiceLevel } from '../../lib/voice-level';
import { getBase, authHeaders, fetchManagedAgents, type ManagedAgent } from '../../lib/api';
import type { StreamState } from '../../types';
import { AnalogClock } from './AnalogClock';

interface EnergyData {
  total_energy_j?: number;
  energy_per_token_j?: number;
  avg_power_w?: number;
  cpu_temp_c?: number | null;
  gpu_temp_c?: number | null;
}

interface TelemetryStats {
  total_requests?: number;
  total_tokens?: number;
  total_latency?: number;
  avg_throughput_tok_per_sec?: number;
}

const SESSION_START_KEY = 'igris-session-start-ms';

function getSessionStartMs(): number {
  const fallback = Date.now();
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return fallback;
    const raw = window.sessionStorage.getItem(SESSION_START_KEY);
    if (raw) {
      const parsed = Number(raw);
      if (Number.isFinite(parsed) && parsed > 0) return parsed;
    }
    window.sessionStorage.setItem(SESSION_START_KEY, String(fallback));
    return fallback;
  } catch {
    return fallback;
  }
}

export function formatSessionUptime(elapsedMs: number): string {
  const totalSeconds = Math.max(0, Math.floor(elapsedMs / 1000));
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  const pad = (n: number) => String(n).padStart(2, '0');
  return hours > 0
    ? `${hours}:${pad(minutes)}:${pad(seconds)}`
    : `${pad(minutes)}:${pad(seconds)}`;
}

export interface LiveRunningAgent {
  id: string;
  managedAgentId?: string;
  name: string;
  activity: string;
  elapsedMs?: number;
}

function findMatchingManagedAgentId(
  managedAgents: ManagedAgent[],
  streamAgentName: string,
): string | undefined {
  const lower = streamAgentName.toLowerCase();
  const matched = managedAgents.find((a) => {
    if (a.status === 'archived') return false;
    if (lower.includes('windows') && (a.config?.desktop_actions === true || a.name.toLowerCase().includes('windows'))) return true;
    if (lower.includes('browser') && (a.config?.browser_preview === true || a.name.toLowerCase().includes('browser'))) return true;
    if (lower.includes('research') && (a.agent_type === 'deep_research' || a.name.toLowerCase().includes('research'))) return true;
    return a.name.toLowerCase() === lower;
  });
  return matched?.id;
}

export function deriveLiveRunningAgents(
  managedAgents: ManagedAgent[],
  streamState?: Partial<StreamState> | null,
): LiveRunningAgent[] {
  const running: LiveRunningAgent[] = managedAgents
    .filter((a) => a.status === 'running')
    .map((a) => ({
      id: a.id,
      managedAgentId: a.id,
      name: a.name,
      activity: a.current_activity || a.agent_type || 'Running',
    }));

  if (streamState?.isStreaming) {
    const phase = streamState.phase?.trim() || '';
    const runningTool = streamState.activeToolCalls?.find((tc) => tc.status === 'running')?.tool;
    const lowerPhase = phase.toLowerCase();

    let streamAgentName = 'Chat Orchestrator';
    if (lowerPhase.includes('windows')) streamAgentName = 'Windows Operator';
    else if (lowerPhase.includes('browser')) streamAgentName = 'Browser Operator';
    else if (lowerPhase.includes('research') || lowerPhase.includes('searching:')) streamAgentName = 'Deep Research';

    const matchedId = findMatchingManagedAgentId(managedAgents, streamAgentName);
    const alreadyListed = running.some(
      (item) =>
        item.managedAgentId === matchedId && matchedId !== undefined
        || item.name.toLowerCase() === streamAgentName.toLowerCase(),
    );
    const liveActivity = runningTool ? `Running ${runningTool}` : phase || 'Generating response';

    if (alreadyListed) {
      for (const item of running) {
        if (
          (matchedId && item.managedAgentId === matchedId)
          || item.name.toLowerCase() === streamAgentName.toLowerCase()
        ) {
          item.activity = liveActivity;
          item.elapsedMs = streamState.elapsedMs;
        }
      }
    } else {
      running.unshift({
        id: `live-stream:${streamAgentName}`,
        managedAgentId: matchedId,
        name: streamAgentName,
        activity: liveActivity,
        elapsedMs: streamState.elapsedMs,
      });
    }
  }

  return running;
}

export function shouldUpdateSavings(
  current: { total_tokens?: number; total_calls?: number } | null | undefined,
  fetched: { total_tokens?: number; total_calls?: number } | null | undefined,
): boolean {
  if (fetched == null) return false;
  if (current == null) return true;
  const currentTokens = current.total_tokens ?? 0;
  const currentCalls = current.total_calls ?? 0;
  const fetchedTokens = fetched.total_tokens ?? 0;
  const fetchedCalls = fetched.total_calls ?? 0;
  return (
    fetchedTokens > currentTokens ||
    (fetchedTokens === currentTokens && fetchedCalls > currentCalls)
  );
}

export function SystemPanel() {
  const navigate = useNavigate();
  const savings = useAppStore((s) => s.savings);
  const setSavings = useAppStore((s) => s.setSavings);
  const toggleSystemPanel = useAppStore((s) => s.toggleSystemPanel);
  const setSelectedAgentId = useAppStore((s) => s.setSelectedAgentId);
  const liveEnergy = useAppStore((s) => s.liveEnergy);
  const streamState = useAppStore((s) => s.streamState);
  const isStreaming = streamState.isStreaming;
  const ttsState = useTtsStore((s) => s.state);
  const stopTts = useTtsStore((s) => s.stop);
  const speechState = useSpeechStatusStore((s) => s.state);

  const [energy, setEnergy] = useState<EnergyData | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryStats | null>(null);
  const [managedAgents, setManagedAgents] = useState<ManagedAgent[]>([]);
  const [apiOnline, setApiOnline] = useState<boolean | null>(null);
  const sessionStartRef = useRef<number | null>(null);
  if (sessionStartRef.current === null) {
    sessionStartRef.current = getSessionStartMs();
  }
  const [uptimeMs, setUptimeMs] = useState(() =>
    Math.max(0, Date.now() - (sessionStartRef.current ?? Date.now())),
  );

  useEffect(() => {
    const tick = () => {
      const start = sessionStartRef.current ?? Date.now();
      setUptimeMs(Math.max(0, Date.now() - start));
    };
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, []);

  const fetchInFlightRef = useRef(false);

  const fetchData = useCallback(async () => {
    if (fetchInFlightRef.current) return;
    fetchInFlightRef.current = true;
    try {
      const base = getBase();
      const [energyRes, telRes, savingsRes, agentsRes] = await Promise.allSettled([
        fetch(`${base}/v1/telemetry/energy`, { headers: authHeaders() }).then((r) => (r.ok ? r.json() : null)),
        fetch(`${base}/v1/telemetry/stats`, { headers: authHeaders() }).then((r) => (r.ok ? r.json() : null)),
        fetch(`${base}/v1/savings`, { headers: authHeaders() }).then((r) => (r.ok ? r.json() : null)),
        fetchManagedAgents(),
      ]);
      const energyOk = energyRes.status === 'fulfilled' && energyRes.value != null;
      const telOk = telRes.status === 'fulfilled' && telRes.value != null;
      if (energyOk) setEnergy(energyRes.value as EnergyData);
      if (telOk) setTelemetry(telRes.value as TelemetryStats);
      if (savingsRes.status === 'fulfilled' && savingsRes.value != null && setSavings) {
        const fetchedSavings = savingsRes.value as { total_tokens?: number; total_calls?: number };
        if (shouldUpdateSavings(useAppStore.getState().savings, fetchedSavings)) {
          setSavings(savingsRes.value);
        }
      }
      if (agentsRes.status === 'fulfilled' && Array.isArray(agentsRes.value)) {
        setManagedAgents(agentsRes.value);
      }
      setApiOnline(energyOk || telOk);
    } catch {
      setApiOnline(false);
    } finally {
      fetchInFlightRef.current = false;
    }
  }, [setSavings]);

  useEffect(() => {
    fetchData();
    const interval = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      void fetchData();
    }, 5000);
    const onVisibilityChange = () => {
      if (!document.hidden) void fetchData();
    };
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisibilityChange);
    }
    return () => {
      clearInterval(interval);
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVisibilityChange);
      }
    };
  }, [fetchData]);

  // Re-fetch when streaming starts or finishes (do not depend on `savings`,
  // which caused a tight loop whenever identical JSON objects were stored).
  useEffect(() => {
    void fetchData();
  }, [isStreaming, fetchData]);

  const runningAgents = deriveLiveRunningAgents(managedAgents, streamState);

  const openAgentPreview = useCallback(
    (agent: LiveRunningAgent) => {
      if (agent.managedAgentId) {
        setSelectedAgentId(agent.managedAgentId);
      }
      navigate('/agents');
    },
    [navigate, setSelectedAgentId],
  );

  const savingsTokens =
    savings?.total_tokens ??
    (savings?.total_prompt_tokens != null || savings?.total_completion_tokens != null
      ? (savings.total_prompt_tokens ?? 0) + (savings.total_completion_tokens ?? 0)
      : 0);
  const totalTokensUsed = Math.max(telemetry?.total_tokens ?? 0, savingsTokens);

  const statusText = isStreaming
    ? 'Streaming'
    : apiOnline === true
      ? 'Online'
      : apiOnline === false
        ? 'Offline'
        : 'Checking';

  const statusColor = isStreaming
    ? 'var(--color-accent)'
    : apiOnline === true
      ? 'var(--color-success)'
      : apiOnline === false
        ? 'var(--color-error)'
        : 'var(--color-text-tertiary)';

  return (
    <div
      className="flex flex-col h-full overflow-y-auto w-[min(280px,90vw)] lg:w-[280px]"
      style={{
        background: 'var(--color-bg)',
        borderLeft: '1px solid var(--color-border)',
      }}
    >
      {/* Header */}
      <div
        className="flex items-center justify-between px-4 py-3 shrink-0"
        style={{ borderBottom: '1px solid var(--color-border)' }}
      >
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold tracking-wide uppercase" style={{ color: 'var(--color-text-secondary)' }}>
            System
          </span>
          <span
            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[10px] font-medium"
            style={{
              background: 'var(--color-bg-secondary)',
              border: '1px solid var(--color-border)',
              color: statusColor,
            }}
            title={`Backend status: ${statusText}`}
          >
            <span
              className="w-1.5 h-1.5 rounded-full"
              style={{ background: statusColor }}
            />
            {statusText}
          </span>
        </div>
        <button
          onClick={toggleSystemPanel}
          className="p-1 rounded-md transition-colors cursor-pointer"
          style={{ color: 'var(--color-text-tertiary)' }}
          aria-label="Close system panel"
          title="Close panel"
        >
          <X size={14} />
        </button>
      </div>

      <div className="flex flex-col flex-1 gap-4 p-4">
        {/* Voice Activity Star & Aura (always visible above Session) */}
        <VoiceActivityCard
          speechState={speechState}
          ttsState={ttsState}
          workload={managedAgents.some((agent) => agent.status === 'running')
            || (isStreaming && streamState.activeToolCalls?.some((tool) => tool.status === 'running'))
            ? 'high'
            : isStreaming || speechState === 'transcribing' || ttsState === 'loading' ? 'working' : 'idle'}
          onStopTts={stopTts}
        />

        {/* Session Stats */}
        <section>
          <h4 className="text-[11px] font-medium uppercase tracking-wide mb-2" style={{ color: 'var(--color-text-tertiary)' }}>
            Session
          </h4>
          <div className="grid grid-cols-2 gap-2">
            <MiniStat icon={Clock} label="Session Uptime" value={formatSessionUptime(uptimeMs)} />
            <MiniStat
              icon={Gauge}
              label="Total Tokens Used"
              value={formatNumber(totalTokensUsed)}
            />
          </div>
        </section>

        {/* Device */}
        <section>
          <h4 className="text-[11px] font-medium uppercase tracking-wide mb-2" style={{ color: 'var(--color-text-tertiary)' }}>
            Device
          </h4>
          <div className="grid grid-cols-2 gap-2">
            {energy?.cpu_temp_c != null && (
              <MiniStat icon={Thermometer} label="CPU Temp" value={String(Math.round(energy.cpu_temp_c))} unit="°C" />
            )}
            {energy?.gpu_temp_c != null && (
              <MiniStat icon={Thermometer} label="GPU Temp" value={String(Math.round(energy.gpu_temp_c))} unit="°C" />
            )}
            <MiniStat
              icon={Zap}
              label="Power"
              value={(liveEnergy?.power_w ?? energy?.avg_power_w ?? 0).toFixed(1)}
              unit="W"
            />
            <MiniStat
              icon={Activity}
              label="Energy"
              value={(
                (Math.max(liveEnergy?.energy_j ?? 0, energy?.total_energy_j ?? 0) / 1000)
              ).toFixed(1)}
              unit="kJ"
            />
          </div>
        </section>

        {/* Running Live Agents */}
        <section aria-label="Running agents">
          <div className="flex items-center justify-between mb-2">
            <h4 className="text-[11px] font-medium uppercase tracking-wide" style={{ color: 'var(--color-text-tertiary)' }}>
              Running Live
            </h4>
            <span
              className="text-[10px] font-medium tabular-nums"
              style={{ color: runningAgents.length > 0 ? 'var(--color-success)' : 'var(--color-text-tertiary)' }}
            >
              {runningAgents.length} active
            </span>
          </div>
          {runningAgents.length === 0 ? (
            <div
              className="rounded-lg px-2.5 py-2 text-[11px]"
              style={{
                background: 'var(--color-bg-secondary)',
                border: '1px solid var(--color-border)',
                color: 'var(--color-text-tertiary)',
              }}
            >
              No agents running live
            </div>
          ) : (
            <div className="flex flex-col gap-1.5">
              {runningAgents.map((agent) => (
                <button
                  key={agent.id}
                  type="button"
                  onClick={() => openAgentPreview(agent)}
                  className="w-full text-left rounded-lg px-2.5 py-2 transition-colors cursor-pointer"
                  style={{
                    background: 'var(--color-bg-secondary)',
                    border: '1px solid color-mix(in srgb, var(--color-success) 35%, var(--color-border))',
                  }}
                  title={`Open preview for ${agent.name}`}
                  aria-label={`Open preview for ${agent.name}`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span
                        className="w-2 h-2 rounded-full shrink-0 animate-pulse"
                        style={{ background: 'var(--color-success)' }}
                      />
                      <span className="text-xs font-medium truncate" style={{ color: 'var(--color-text)' }}>
                        {agent.name}
                      </span>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      {agent.elapsedMs != null && agent.elapsedMs > 0 && (
                        <span
                          className="text-[10px] tabular-nums"
                          style={{ color: 'var(--color-text-tertiary)' }}
                        >
                          {(agent.elapsedMs / 1000).toFixed(0)}s
                        </span>
                      )}
                      <ChevronRight size={12} style={{ color: 'var(--color-text-tertiary)' }} />
                    </div>
                  </div>
                  <div
                    className="text-[10px] truncate mt-0.5 pl-3.5"
                    style={{ color: 'var(--color-text-secondary)' }}
                    title={agent.activity}
                  >
                    {agent.activity}
                  </div>
                </button>
              ))}
            </div>
          )}
        </section>

        {/* Analog Clock */}
        <div className="mt-auto flex justify-center pt-2">
          <AnalogClock />
        </div>
      </div>
    </div>
  );
}

function MiniStat({
  icon: Icon,
  label,
  value,
  unit,
  className = '',
}: {
  icon: typeof Zap;
  label: string;
  value: string;
  unit?: string;
  className?: string;
}) {
  return (
    <div
      className={`rounded-lg px-2.5 py-2 ${className}`.trim()}
      style={{ background: 'var(--color-bg-secondary)', border: '1px solid var(--color-border)' }}
    >
      <div className="flex items-center gap-1 mb-0.5">
        <Icon size={10} style={{ color: 'var(--color-accent)' }} />
        <span className="text-[10px]" style={{ color: 'var(--color-text-tertiary)' }}>
          {label}
        </span>
      </div>
      <div className="text-sm font-semibold" style={{ color: 'var(--color-text)' }}>
        {value}
        {unit && (
          <span className="text-[10px] font-normal ml-0.5" style={{ color: 'var(--color-text-tertiary)' }}>
            {unit}
          </span>
        )}
      </div>
    </div>
  );
}

function formatNumber(n: number): string {
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + 'M';
  if (n >= 1_000) return (n / 1_000).toFixed(1) + 'K';
  return String(n);
}

function VoiceActivityCard({
  speechState,
  ttsState,
  workload,
  onStopTts,
}: {
  speechState: 'idle' | 'recording' | 'transcribing';
  ttsState: 'idle' | 'loading' | 'speaking' | 'paused';
  workload: 'idle' | 'working' | 'high';
  onStopTts: () => void;
}) {
  const stageRef = useRef<HTMLDivElement>(null);
  const isMic = speechState === 'recording' || speechState === 'transcribing';
  const isRecording = speechState === 'recording';
  const isPending = workload !== 'idle' && !isRecording && ttsState !== 'speaking';
  const isIdle = !isMic && ttsState !== 'speaking' && ttsState !== 'loading' && workload === 'idle';
  const label =
    isRecording
      ? 'Listening…'
      : speechState === 'transcribing'
        ? 'Transcribing…'
        : ttsState === 'loading'
          ? 'Preparing voice…'
          : ttsState === 'speaking'
            ? 'Speaking'
            : ttsState === 'paused'
              ? 'Paused'
              : workload === 'high' ? 'Running a task' : workload === 'working' ? 'Working' : 'Voice ready';
  const accentColor = isRecording
    ? 'var(--color-error)'
    : isIdle
      ? 'var(--color-text-tertiary)'
      : 'var(--color-accent)';
  const Icon = isMic ? Mic : Volume2;

  useEffect(() => {
    return subscribeVoiceLevel((level) => {
      if (stageRef.current) {
        stageRef.current.style.setProperty('--voice-level', level.toFixed(3));
      }
    });
  }, []);

  return (
    <section aria-label="Voice activity" className="flex flex-col items-center py-1">
      <div className="w-full flex items-center justify-between mb-1">
        <div className="flex items-center gap-1.5">
          <Icon size={12} style={{ color: accentColor }} />
          <span className="text-[11px] font-medium" style={{ color: 'var(--color-text)' }}>
            {label}
          </span>
        </div>
        {!isMic && ttsState !== 'idle' && (
          <button
            onClick={onStopTts}
            className="p-1 rounded transition-colors cursor-pointer"
            style={{ color: 'var(--color-text-tertiary)' }}
            title="Stop speaking"
            aria-label="Stop speaking"
          >
            <Square size={10} />
          </button>
        )}
      </div>
      <div
        ref={stageRef}
        className={`siri-aura-stage${isPending ? ' siri-aura-stage--pending' : isIdle ? ' siri-aura-stage--idle' : ''}`}
        data-workload={workload}
        aria-hidden="true"
      >
        <span className={`siri-aura-halo${isRecording ? ' siri-aura-halo--recording' : ''}`} />
        <svg
          viewBox="0 0 64 64"
          className={`jarvis-star-logo${isRecording ? ' jarvis-star-logo--recording' : ''}`}
          fill="none"
        >
          <defs>
            <linearGradient
              id={isRecording ? 'jarvisStarRecGrad' : 'jarvisStarGrad'}
              x1="8"
              y1="8"
              x2="56"
              y2="56"
              gradientUnits="userSpaceOnUse"
            >
              <stop offset="0%" stopColor="var(--voice-star-start)" />
              <stop offset="55%" stopColor="var(--voice-star-middle)" />
              <stop offset="100%" stopColor="var(--voice-star-end)" />
            </linearGradient>
          </defs>
          {/* Main 4-point Jarvis star logo */}
          <path
            d="M32 6C34.2 21.2 42.8 29.8 58 32C42.8 34.2 34.2 42.8 32 58C29.8 42.8 21.2 34.2 6 32C21.2 29.8 29.8 21.2 32 6Z"
            fill={`url(#${isRecording ? 'jarvisStarRecGrad' : 'jarvisStarGrad'})`}
          />
          {/* Secondary companion sparkle */}
          <path
            className="jarvis-star-spark"
            d="M50 8C50.7 12.2 52.8 14.3 57 15C52.8 15.7 50.7 17.8 50 22C49.3 17.8 47.2 15.7 43 15C47.2 14.3 49.3 12.2 50 8Z"
            fill={`url(#${isRecording ? 'jarvisStarRecGrad' : 'jarvisStarGrad'})`}
          />
        </svg>
      </div>
    </section>
  );
}
