import { useEffect } from 'react';
import { toast } from 'sonner';
import { claimIdleCheckIn, getBase, isTauri } from '../lib/api';
import { useAppStore } from '../lib/store';
import { useTtsStore } from '../lib/tts';
import { useSpeechStatusStore } from './useSpeech';

const IDLE_MS = 15 * 60 * 1000;
const POLL_MS = 2 * 60 * 1000;
const CHECK_IN_ID = 'personal-idle-check-in';
const ACTIVITY_EVENTS = ['keydown', 'pointerdown', 'wheel'] as const;
const LOOPBACK_HOSTS = ['localhost', '127.0.0.1', '[::1]'];

export function stopIdleCheckIn() {
  const tts = useTtsStore.getState();
  if (tts.speakingId === CHECK_IN_ID) tts.stop(CHECK_IN_ID);
}

export function useIdleCheckIn() {
  useEffect(() => {
    if (!isTauri() && !LOOPBACK_HOSTS.includes(window.location.hostname)) return;
    let lastActivity = performance.now();
    let cancelled = false;
    let checking = false;

    function recordActivity() {
      lastActivity = performance.now();
      stopIdleCheckIn();
    }

    function eligible() {
      const { settings, streamState, queuedMessages } = useAppStore.getState();
      return !cancelled && performance.now() - lastActivity >= IDLE_MS
        && (settings.voiceOutputEnabled || settings.voiceAutoplay)
        && !streamState.isStreaming && !queuedMessages.length
        && useSpeechStatusStore.getState().state === 'idle'
        && useTtsStore.getState().state === 'idle'
        && navigator.mediaSession?.playbackState !== 'playing'
        && !Array.from(document.querySelectorAll<HTMLMediaElement>('audio,video'))
          .some((media) => !media.paused && !media.ended);
    }

    async function maybeCheckIn() {
      if (checking || !eligible()) return;
      checking = true;
      try {
        if (!LOOPBACK_HOSTS.includes(new URL(getBase() || window.location.href).hostname)) return;
        const tts = useTtsStore.getState();
        if (tts.available !== true) await tts.ensureHealth();
        if (!eligible() || useTtsStore.getState().available !== true) return;
        const prompt = await claimIdleCheckIn();
        if (!prompt || !eligible()) return;
        toast.info(prompt.text);
        await useTtsStore.getState().speak(CHECK_IN_ID, prompt.text, {
          voiceId: prompt.voice_id || undefined,
          personal: true,
          owner: 'check_in',
        });
      } catch {
        // An optional check-in should stay silent when the service is unavailable.
      } finally {
        checking = false;
      }
    }

    for (const event of ACTIVITY_EVENTS) document.addEventListener(event, recordActivity, { passive: true });
    const timer = window.setInterval(() => void maybeCheckIn(), POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      for (const event of ACTIVITY_EVENTS) document.removeEventListener(event, recordActivity);
      stopIdleCheckIn();
    };
  }, []);
}
