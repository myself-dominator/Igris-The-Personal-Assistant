import { describe, expect, it } from 'vitest';
import type { ChatMessage } from '../types';
import { connectorFollowup } from './chat-actions';
import { recentChatContext, scopeChatTopic, withoutLocalNotes } from './chat-topic';

function history(...contents: string[]): ChatMessage[] {
  return contents.map((content, index) => ({
    id: String(index), role: index % 2 === 0 ? 'user' : 'assistant', content, timestamp: index,
  }));
}

describe('chat topic boundaries', () => {
  it('keeps previous topics and answers in model context when routing switches subjects', () => {
    const messages = history('Tell me about Dune', 'Arrakis is the setting.', 'What about Doomsday?', ' ', 'Which planet did you mention earlier?');
    expect(scopeChatTopic(messages).messages[0].content).toBe('What about Doomsday?');
    expect(recentChatContext(messages).map((message) => message.content)).toEqual([
      'Tell me about Dune', 'Arrakis is the setting.', 'What about Doomsday?', 'Which planet did you mention earlier?',
    ]);
  });
  it('switches from Dune to Doomsday and carries only the news intent', () => {
    const result = scopeChatTopic(history('Tell me the latest news about Dune', 'Dune news.', 'What about Doomsday?'));
    expect(result.messages.map((message) => message.content)).toEqual(['What about Doomsday?']);
    expect(result.latestRequest).toBe('What is the latest news about Doomsday?');
  });

  it('does not reuse the previous intent when the new subject has a specific question', () => {
    const result = scopeChatTopic(history('Latest news about Dune', 'Dune news.', 'What about Doomsday release date?'));
    expect(result.messages).toHaveLength(1);
    expect(result.latestRequest).toBe('What about Doomsday release date?');
  });

  it('separates titles that share a franchise name and keeps follow-ups about the new subject', () => {
    const result = scopeChatTopic(history(
      'Tell me about Avengers Infinity War', 'An older Avengers movie.',
      'Tell me about Avengers Doomsday', 'A newer Avengers movie.', 'When is its release date?',
    ));
    expect(result.messages.map((message) => message.content)).toEqual([
      'Tell me about Avengers Doomsday', 'A newer Avengers movie.', 'When is its release date?',
    ]);
  });

  it('preserves referential follow-ups and does not attach private-source context to a named topic', () => {
    const result = scopeChatTopic(history('Tell me about Dune', 'Dune overview.', 'What about its cast?'));
    expect(result.messages).toHaveLength(3);
    expect(connectorFollowup('Tell me more about Doomsday', 'Find the files in my Google Drive'))
      .toBe('Tell me more about Doomsday');
    expect(connectorFollowup("What's there?", 'Find the files in my Google Drive')).toContain('Google Drive');
  });
});

it('does not place saved and opened notes in later prompts', () => {
  const messages = history('Save note Lab: private', 'Saved', 'Open note Lab', 'private', 'What time is it?');
  expect(withoutLocalNotes(messages)).toEqual([messages[4]]);
});

it('keeps the latest request intact and bounds older context', () => {
  const messages = history('First', 'x'.repeat(5000), 'y'.repeat(6000));
  const result = recentChatContext(messages);
  expect(result[1]).toEqual(messages[2]);
  expect(result[0].content.length).toBeLessThanOrEqual(3073);
});
