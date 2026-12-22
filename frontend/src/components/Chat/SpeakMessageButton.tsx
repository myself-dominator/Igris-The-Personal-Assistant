import { Volume2, Pause, Play } from 'lucide-react';
import { useTts } from '../../hooks/useTts';
import { formatErrorText } from '../../lib/error-guide';
import { useAppStore } from '../../lib/store';

interface Props {
  messageId: string;
  content: string;
}

/** Reads one assistant message aloud through the server's TTS backend. */
export function SpeakMessageButton({ messageId, content }: Props) {
  const voiceOutputEnabled = useAppStore((s) => s.settings.voiceOutputEnabled);
  const { speak, pause, resume, speakingId, available, state, error, errorId } = useTts();

  if (!voiceOutputEnabled || !available) return null;

  // Playback is global, so this button reflects the shared utterance only when
  // that utterance is this message.
  const isMine = speakingId === messageId;
  const busy = isMine && state !== 'idle';
  const paused = isMine && state === 'paused';
  const rawError = errorId === messageId ? error : null;
  const messageError = rawError ? formatErrorText(rawError, { area: 'tts' }) : null;
  const label = paused ? 'Resume reading message' : busy ? 'Pause reading message' : 'Read message aloud';

  return (
    <>
      <button
        onClick={() => {
          if (paused) resume();
          else if (busy) pause();
          else void speak(messageId, content);
        }}
        className="p-1 rounded opacity-0 group-hover:opacity-100 transition-opacity cursor-pointer"
        style={{
          color: busy ? 'var(--color-accent)' : 'var(--color-text-tertiary)',
          opacity: busy ? 1 : undefined,
        }}
        title={messageError || label}
        aria-label={label}
      >
        {paused ? <Play size={14} /> : busy ? <Pause size={14} /> : <Volume2 size={14} />}
      </button>
      {messageError && (
        <span role="alert" className="text-xs" style={{ color: 'var(--color-error)' }}>
          {messageError}
        </span>
      )}
    </>
  );
}
