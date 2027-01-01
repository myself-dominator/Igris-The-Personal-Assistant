import { expect, it, vi } from 'vitest';
import { invoke } from '@tauri-apps/api/core';
import { configureNativeVoiceShortcut, DEFAULT_VOICE_SHORTCUT, voiceShortcutForEvent } from './voice-shortcut';

vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }));

it('keeps the physical Ctrl+Alt+I voice chord distinct from Ctrl+I', () => {
  const chord = { code: 'KeyI', key: 'í', ctrlKey: true, altKey: true };
  expect(voiceShortcutForEvent(chord as KeyboardEvent)).toBe(DEFAULT_VOICE_SHORTCUT);
  expect(voiceShortcutForEvent({ ...chord, altKey: false } as KeyboardEvent)).toBe('Ctrl+I');
});

it('applies the latest shortcut after an in-flight registration fails', async () => {
  let failRegistration!: (error: Error) => void;
  const initialRegistration = new Promise<void>((_, reject) => { failRegistration = reject; });
  const invokeMock = vi.mocked(invoke);
  invokeMock.mockReturnValueOnce(initialRegistration).mockResolvedValueOnce(undefined);

  const initial = configureNativeVoiceShortcut(DEFAULT_VOICE_SHORTCUT);
  const cleared = configureNativeVoiceShortcut('');
  await Promise.resolve();
  expect(invokeMock).toHaveBeenCalledTimes(1);

  const rejected = expect(initial).rejects.toThrow('Shortcut is in use');
  failRegistration(new Error('Shortcut is in use'));
  await rejected;
  await cleared;
  expect(invokeMock).toHaveBeenNthCalledWith(2, 'configure_voice_shortcut', { shortcut: '' });
});
