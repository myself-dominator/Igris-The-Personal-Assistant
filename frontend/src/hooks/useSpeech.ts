import { useState, useCallback, useRef, useEffect } from 'react';
import { create } from 'zustand';
import { transcribeAudio, fetchSpeechHealth } from '../lib/api';
import { useAppStore } from '../lib/store';
import { startStreamAnalyser, stopVoiceAnalyser } from '../lib/voice-level';

export type SpeechState = 'idle' | 'recording' | 'transcribing';
const TRANSCRIPTION_TIMEOUT_MS = 30_000;
const MODEL_LOAD_TIMEOUT_MS = 190_000;

export const useSpeechStatusStore = create<{ state: SpeechState }>(() => ({
  state: 'idle',
}));

export function useSpeech() {
  const [state, setLocalState] = useState<SpeechState>('idle');
  const setState = useCallback((next: SpeechState) => {
    setLocalState(next);
    useSpeechStatusStore.setState({ state: next });
  }, []);
  const [error, setError] = useState<string | null>(null);
  const [available, setAvailable] = useState(false);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);
  const mounted = useRef(true);
  const starting = useRef(false);
  const transcription = useRef<AbortController | null>(null);

  // Check if speech backend is available on mount
  useEffect(() => {
    fetchSpeechHealth()
      .then((health) => setAvailable(health.available))
      .catch(() => setAvailable(false));
  }, []);

  const startRecording = useCallback(async (): Promise<boolean> => {
    if (!mounted.current || starting.current || transcription.current || mediaRecorderRef.current?.state === 'recording') return false;
    setError(null);

    if (!navigator.mediaDevices?.getUserMedia) {
      setError('Microphone not supported in this browser');
      return false;
    }

    starting.current = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: { ideal: 1 },
          echoCancellation: { ideal: true },
          noiseSuppression: { ideal: true },
          autoGainControl: { ideal: true },
        },
      });
      if (!mounted.current) {
        stream.getTracks().forEach((track) => track.stop());
        return false;
      }
      streamRef.current = stream;

      const recorder = new MediaRecorder(stream);
      chunksRef.current = [];

      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunksRef.current.push(e.data);
      };

      recorder.start();
      mediaRecorderRef.current = recorder;
      startStreamAnalyser(stream);
      setState('recording');
      return true;
    } catch (err) {
      streamRef.current?.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
      if (mounted.current) {
        const name = err instanceof DOMException ? err.name : '';
        setError(name === 'NotAllowedError' ? 'Allow microphone access for this Igris tab and try again.'
          : name === 'NotFoundError' ? 'Windows or the browser did not find a microphone.'
          : name === 'NotReadableError' ? 'The microphone could not be opened. Check whether another app is using it.'
          : err instanceof Error ? err.message : 'Could not start microphone recording.');
        setState('idle');
      }
      return false;
    } finally {
      starting.current = false;
    }
  }, []);

  const cancelTranscription = useCallback(() => transcription.current?.abort(), []);

  const stopRecording = useCallback(async (discard = false): Promise<string> => {
    return new Promise((resolve, reject) => {
      const recorder = mediaRecorderRef.current;
      if (!recorder || recorder.state !== 'recording') {
        reject(new Error('Not recording'));
        return;
      }

      recorder.onstop = async () => {
        stopVoiceAnalyser();
        // Stop all audio tracks
        streamRef.current?.getTracks().forEach((track) => track.stop());
        streamRef.current = null;

        const blob = new Blob(chunksRef.current, { type: recorder.mimeType || 'audio/webm' });
        chunksRef.current = [];

        if (discard || !blob.size) {
          setState('idle');
          resolve('');
          return;
        }

        const controller = new AbortController();
        transcription.current = controller;
        setState('transcribing');
        const model = useAppStore.getState().settings.transcriptionModel;
        const timeout = window.setTimeout(() => controller.abort(new DOMException(
          'Transcription timed out. Try a shorter recording.', 'TimeoutError',
        )), model ? MODEL_LOAD_TIMEOUT_MS : TRANSCRIPTION_TIMEOUT_MS);
        try {
          const extension = blob.type.includes('mp4') ? 'mp4' : blob.type.includes('ogg') ? 'ogg' : 'webm';
          const result = await transcribeAudio(blob, `recording.${extension}`, { model, signal: controller.signal });
          // Preserve line breaks, punctuation, spacing inside paths and numeric values.
          resolve(result.text.replace(/\r\n?/g, '\n').replace(/[ \t]+\n/g, '\n').trim());
        } catch (err) {
          const cause = controller.signal.aborted ? controller.signal.reason : err;
          if (cause instanceof DOMException && cause.name === 'AbortError') resolve('');
          else {
            if (mounted.current) setError(cause instanceof Error ? cause.message : 'Transcription failed');
            reject(cause);
          }
        } finally {
          window.clearTimeout(timeout);
          transcription.current = null;
          if (mounted.current) setState('idle');
        }
      };

      recorder.stop();
    });
  }, []);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      cancelTranscription();
      stopVoiceAnalyser();
      streamRef.current?.getTracks().forEach((track) => track.stop());
      useSpeechStatusStore.setState({ state: 'idle' });
    };
  }, [cancelTranscription]);

  return {
    state,
    error,
    available,
    startRecording,
    stopRecording,
    cancelTranscription,
    isRecording: state === 'recording',
    isTranscribing: state === 'transcribing',
  };
}
