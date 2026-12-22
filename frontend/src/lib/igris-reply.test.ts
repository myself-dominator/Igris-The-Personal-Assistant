import { describe, expect, it } from 'vitest';
import { finishIgrisReply } from './igris-reply';

const chat = { application: 'General', taskKind: 'quick_chat', targetAgent: 'chat' } as const;

describe('Igris result follow-ups', () => {
  it('adds a next step based on the result context and keeps the answer first', () => {
    expect(finishIgrisReply('42.', 'Calculate seven times six', chat, false))
      .toBe('42.\n\nWant me to show the calculation?');
    expect(finishIgrisReply('There is a meeting at 3 PM.', 'Check my calendar', chat, false))
      .toContain('Want me to check the next free slot?');
  });

  it('replaces a boilerplate closing without duplicating a useful question', () => {
    expect(finishIgrisReply('I found three files. Can I help with anything else?', 'List files in Drive', chat, true))
      .toBe('I found three files.\n\nShall I spare you the folder maze and narrow this down?');
    const alreadyAsked = 'I found three files. Want the filenames?';
    expect(finishIgrisReply(alreadyAsked, 'List files in Drive', chat, true)).toBe(alreadyAsked);
  });

  it('preserves exact-output and approval flows and handles failures plainly', () => {
    expect(finishIgrisReply('42', 'What is seven times six? Reply with just the number.', chat, false)).toBe('42');
    expect(finishIgrisReply('Approval required to send the email.', 'Send this email', chat, false))
      .toBe('Approval required to send the email.');
    expect(finishIgrisReply('Could not open the app.', 'Open the app', chat, false))
      .toBe('Could not open the app.\n\nWant me to check what blocked it?');
  });
});
