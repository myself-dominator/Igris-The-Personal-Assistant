import { useCallback, useEffect, useRef } from 'react';
import { toast } from 'sonner';
import { useVoiceShortcutRequest } from '../lib/voice-shortcut';
import { sampleVoiceLevel } from '../lib/voice-level';

const SILENCE_MS = 1000;
const WAIT_FOR_VOICE_MS = 6000;
const MAX_RECORDING_MS = 30000;

interface Options {
  unavailable: string | null;
  pauseMs?: number;
  start: () => Promise<boolean>;
  stop: (discard?: boolean) => Promise<string>;
  submit: (text: string) => Promise<void>;
  draft: (text: string) => void;
}

export function useVoiceCommand(options: Options) {
  const latest = useRef(options);
  latest.current = options;
  const phase = useRef<'idle' | 'starting' | 'recording' | 'finishing'>('idle');
  const timer = useRef<number | undefined>(undefined);
  const cancelled = useRef(false);
  const requested = useVoiceShortcutRequest((state) => state.pending);

  const finish = useCallback(async (mode: 'send' | 'draft' | 'discard' = 'send') => {
    if (phase.current !== 'recording') return;
    phase.current = 'finishing';
    window.clearInterval(timer.current);
    try {
      const text = (await latest.current.stop(mode === 'discard')).trim();
      if (mode === 'discard' || cancelled.current) return;
      if (!text) toast.info('No speech was transcribed.');
      else if (mode === 'draft') {
        latest.current.draft(text);
        toast.info('Quiet recording transcribed. Check the text before sending.');
      } else await latest.current.submit(text);
    } catch {
      // The recorder reports transcription failures through its existing error state.
    } finally {
      phase.current = 'idle';
    }
  }, []);

  const toggle = useCallback(async () => {
    if (phase.current === 'recording') return finish();
    if (phase.current !== 'idle') return;
    if (latest.current.unavailable) {
      toast.info(latest.current.unavailable);
      return;
    }
    phase.current = 'starting';
    cancelled.current = false;
    if (!await latest.current.start()) {
      phase.current = 'idle';
      return;
    }
    phase.current = 'recording';
    if (cancelled.current) return finish('discard');
    toast.info('Listening for a command.');
    const began = performance.now();
    let lastVoice: number | undefined;
    timer.current = window.setInterval(() => {
      const now = performance.now();
      if (sampleVoiceLevel() >= 0.02) lastVoice = now;
      if (lastVoice === undefined && now - began >= WAIT_FOR_VOICE_MS) {
        void finish('draft');
      } else if (now - began >= MAX_RECORDING_MS || (lastVoice !== undefined && now - lastVoice >= (latest.current.pauseMs ?? SILENCE_MS))) {
        void finish();
      }
    }, 50);
  }, [finish]);

  useEffect(() => {
    if (!requested) return;
    useVoiceShortcutRequest.setState({ pending: false });
    void toggle();
  }, [requested, toggle]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && phase.current !== 'idle') {
        cancelled.current = true;
        void finish('discard');
      }
    };
    window.addEventListener('keydown', onKey);
    return () => {
      cancelled.current = true;
      window.clearInterval(timer.current);
      window.removeEventListener('keydown', onKey);
    };
  }, [finish]);

  return { toggle, isActive: () => phase.current !== 'idle' };
}
