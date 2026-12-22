import { describe, expect, it } from 'vitest';
import { explainError, formatErrorMarkdown, formatErrorText } from './error-guide';

describe('error-guide', () => {
  it('explains offline backend failures with cause and fix', () => {
    const info = explainError(new Error('Failed to fetch'), { area: 'chat' });
    expect(info.title).toContain('Cannot connect');
    expect(info.cause.length).toBeGreaterThan(10);
    expect(info.fix).toContain('jarvis serve');
  });

  it('explains embedding-model selection errors clearly', () => {
    const md = formatErrorMarkdown(new Error('Chat request failed (400): model does not support generate'), {
      area: 'chat',
      model: 'nomic-embed-text:latest',
    });
    expect(md.startsWith('Error: ')).toBe(true);
    expect(md).toContain('**What caused it:**');
    expect(md).toContain('**How to fix:**');
    expect(md).toContain('Auto Switch');
  });

  it('explains microphone permission errors and missing operators', () => {
    const mic = explainError('NotAllowedError: Permission denied', { area: 'speech' });
    expect(mic.title).toContain('Microphone');
    expect(mic.fix).toContain('Microphone');

    const agentText = formatErrorText(new Error('Windows Operator is not set up.'), {
      area: 'agent',
      agentName: 'Windows Operator',
    });
    expect(agentText).toContain('Cause:');
    expect(agentText).toContain('Fix:');
  });
});
