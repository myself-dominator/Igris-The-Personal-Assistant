import { create } from 'zustand';
import { invoke } from '@tauri-apps/api/core';

export const DEFAULT_VOICE_SHORTCUT = 'Ctrl+Alt+I';

const MODIFIERS = ['Ctrl', 'Alt', 'Shift', 'Super'] as const;

export function normalizeVoiceShortcut(value: string): string | null {
  const parts = value.trim().split('+').map((part) => part.trim().toLowerCase());
  const key = parts.pop() ?? '';
  const modifiers = parts.map((part) => MODIFIERS.find((name) => name.toLowerCase() === part));
  if (!modifiers.length || modifiers.some((part) => !part) || new Set(modifiers).size !== modifiers.length) return null;
  if (!/^(?:[a-z0-9]|f(?:[1-9]|1[0-2]))$/.test(key)) return null;
  return [...MODIFIERS.filter((name) => modifiers.includes(name)), key.toUpperCase()].join('+');
}

export function voiceShortcutForEvent(event: KeyboardEvent): string | null {
  const code = /^(?:Key([A-Z])|Digit([0-9])|(F(?:[1-9]|1[0-2])))$/.exec(event.code);
  const key = code?.slice(1).find(Boolean) ?? event.key;
  return normalizeVoiceShortcut([
    event.ctrlKey && 'Ctrl', event.altKey && 'Alt', event.shiftKey && 'Shift',
    event.metaKey && 'Super', key,
  ].filter(Boolean).join('+'));
}

export const useVoiceShortcutRequest = create<{ pending: boolean }>(() => ({ pending: false }));

let registration = Promise.resolve();

export function configureNativeVoiceShortcut(shortcut: string): Promise<void> {
  const pending = registration.then(() => invoke<void>('configure_voice_shortcut', { shortcut }));
  registration = pending.catch(() => {});
  return pending;
}
