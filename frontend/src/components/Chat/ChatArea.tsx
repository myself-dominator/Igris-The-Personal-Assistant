import { memo, useRef, useEffect, useState, useCallback } from 'react';
import { useShallow } from 'zustand/react/shallow';
import { useNavigate } from 'react-router';
import { MessageBubble } from './MessageBubble';
import { InputArea } from './InputArea';
import { StreamingDots } from './StreamingDots';
import { useAppStore } from '../../lib/store';
import { shouldAutoplayFinishedReply, takeSpeechChunk, useTtsStore } from '../../lib/tts';
import { RefreshCw } from 'lucide-react';
import { listConnectors } from '../../lib/connectors-api';
import type { ConnectorInfo } from '../../types/connectors';

const ChatMessageRow = memo(MessageBubble);
const ChatComposer = memo(InputArea);

function getGreeting(): string {
  const hour = new Date().getHours();
  if (hour < 12) return 'Good morning';
  if (hour < 18) return 'Good afternoon';
  return 'Good evening';
}

export function ChatArea() {
  const activeId = useAppStore((s) => s.activeId);
  const messages = useAppStore((s) => s.messages);
  const streamState = useAppStore(useShallow((s) => ({
    isStreaming: s.streamState.isStreaming,
    conversationId: s.streamState.conversationId,
    content: s.streamState.content,
    phase: s.streamState.phase,
  })));
  const navigate = useNavigate();
  const listRef = useRef<HTMLDivElement>(null);
  const shouldAutoScroll = useRef(true);
  const wasStreaming = useRef(false);
  const lastScrollTop = useRef(0);
  const isCurrentChatStreaming = streamState.isStreaming && streamState.conversationId === activeId;

  const voiceOutputEnabled = useAppStore((s) => s.settings.voiceOutputEnabled);
  const voiceAutoplay = useAppStore((s) => s.settings.voiceAutoplay);
  useEffect(() => {
    const tts = useTtsStore.getState();
    if (voiceOutputEnabled) void tts.ensureHealth();
    else if (tts.speakingId && useAppStore.getState().messages.some((message) => message.id === tts.speakingId)) tts.stop();
  }, [voiceOutputEnabled]);

  const streamingConversationRef = useRef<string | null>(null);
  const speechCursor = useRef<{ conversationId: string; messageId: string; offset: number } | null>(null);
  useEffect(() => {
    const last = messages[messages.length - 1];
    const speechAllowed = voiceOutputEnabled && (voiceAutoplay || last?.speakReply === true);
    const tts = useTtsStore.getState();
    const cursor = speechCursor.current;
    if (cursor && (cursor.conversationId !== activeId || cursor.messageId !== last?.id
      || !speechAllowed)) {
      if (tts.speakingId === cursor.messageId) tts.stop();
      speechCursor.current = null;
    }
    const justFinished = shouldAutoplayFinishedReply(
      streamingConversationRef.current, activeId, streamState.isStreaming, last, tts.autoSpokenId,
    );
    streamingConversationRef.current = isCurrentChatStreaming ? activeId : null;

    if (!isCurrentChatStreaming && !justFinished) return;
    if (!speechAllowed || last?.role !== 'assistant' || activeId === null) return;

    const text = justFinished ? last.content : streamState.content;
    if (text.startsWith('Error:') || text === '(Generation stopped)' || text === '(Task stopped)') return;
    const offset = speechCursor.current?.offset ?? 0;
    if (!takeSpeechChunk(text, offset, justFinished)) return;

    const flushSpeechChunks = () => {
      const app = useAppStore.getState();
      const currentTts = useTtsStore.getState();
      if (app.activeId !== activeId || app.messages[app.messages.length - 1]?.id !== last.id) return;
      if (!app.settings.voiceOutputEnabled || (!app.settings.voiceAutoplay && !last.speakReply)) return;
      if (currentTts.available !== true || currentTts.autoSpokenId === last.id) return;

      const position = speechCursor.current ?? { conversationId: activeId, messageId: last.id, offset: 0 };
      speechCursor.current = position;
      let chunk = takeSpeechChunk(text, position.offset, justFinished);
      while (chunk) {
        position.offset += chunk.length;
        currentTts.queueSpeech(last.id, chunk);
        chunk = takeSpeechChunk(text, position.offset, justFinished);
      }
      if (justFinished) currentTts.markAutoSpoken(last.id);
    };

    if (tts.available === true) {
      flushSpeechChunks();
    } else {
      // Wait for the initial TTS health probe only when availability isn't confirmed yet.
      void tts.ensureHealth().then(flushSpeechChunks);
    }
  }, [activeId, messages, streamState.content, streamState.isStreaming, isCurrentChatStreaming, voiceOutputEnabled, voiceAutoplay]);
  const currentStreamContent = isCurrentChatStreaming ? streamState.content : '';

  const [reconnect, setReconnect] = useState<ConnectorInfo[]>([]);

  useEffect(() => {
    let stopped = false;
    const refresh = () => void listConnectors().then((list) => {
      if (!stopped) {
        setReconnect(list.filter(c => !c.connected && c.oauth_setup?.has_credentials));
      }
    }).catch(() => {});
    refresh();
    window.addEventListener('focus', refresh);
    return () => {
      stopped = true;
      window.removeEventListener('focus', refresh);
    };
  }, []);

  useEffect(() => {
    // Sending a message always pins the view to the bottom, even if the
    // user had scrolled up to read earlier messages.
    if (isCurrentChatStreaming && !wasStreaming.current) {
      shouldAutoScroll.current = true;
    }
    wasStreaming.current = isCurrentChatStreaming;
    if (shouldAutoScroll.current && listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [messages, currentStreamContent, isCurrentChatStreaming]);

  const handleScroll = () => {
    if (!listRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = listRef.current;
    const distance = scrollHeight - scrollTop - clientHeight;
    const scrolledUp = scrollTop < lastScrollTop.current;
    lastScrollTop.current = scrollTop;
    if (scrolledUp && distance >= 1) {
      // Any upward scroll away from the bottom stops autoscroll immediately,
      // so streaming content never fights the user (no jitter). Sub-1px
      // upward movement (elastic bounce settling at the bottom) is ignored.
      shouldAutoScroll.current = false;
    } else if (!scrolledUp) {
      // Re-engage when scrolled back to the bottom. < 2 rather than < 1:
      // at fractional zoom levels the at-bottom residual can reach 1px,
      // which would otherwise leave autoscroll permanently disengaged.
      shouldAutoScroll.current = distance < 2;
    }
  };

  const isEmpty = messages.length === 0 && !isCurrentChatStreaming;
  const pendingPrompt = isCurrentChatStreaming
    ? [...messages].reverse().find(message => message.role === 'user')?.id
    : undefined;

  return (
    <div className="flex flex-col h-full min-w-0">
      <div
        ref={listRef}
        onScroll={handleScroll}
        className="flex-1 overflow-y-auto"
      >
        {isEmpty ? (
          <div className="flex flex-col items-center justify-center min-h-full px-4 py-4">
            <div className="my-auto flex flex-col items-center max-w-full">
              <img src="/igris-mark.svg" alt="" className="h-10 w-10 sm:h-12 sm:w-12 mb-3 sm:mb-4 shrink-0" />
              <h2 className="text-lg sm:text-xl font-semibold mb-1.5 sm:mb-2 text-center" style={{ color: 'var(--color-text)' }}>
                {getGreeting()}
              </h2>
              <p className="text-xs sm:text-sm text-center max-w-sm mb-4 sm:mb-6" style={{ color: 'var(--color-text-secondary)' }}>
                Ask anything. Your AI runs locally — private, fast, and always available.
              </p>

              {reconnect.length > 0 && (
                <div className="flex flex-wrap justify-center gap-2">
                  {reconnect.map(connector => (
                    <button
                      key={connector.connector_id}
                      type="button"
                      onClick={() => navigate('/data-sources')}
                      className="flex items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-secondary)] px-3 py-2 text-xs text-[var(--color-text-secondary)] hover:border-[var(--color-accent)]"
                    >
                      <RefreshCw size={14} aria-hidden="true" />
                      Reconnect {connector.display_name}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        ) : (
          <div className="max-w-[var(--chat-max-width)] mx-auto px-4 py-6">
            {messages.map((msg, i) => {
              const isLastAssistant =
                i === messages.length - 1 && msg.role === 'assistant';
              return (
                <ChatMessageRow
                  key={msg.id}
                  message={msg}
                  isLive={isLastAssistant && isCurrentChatStreaming}
                  pending={msg.id === pendingPrompt}
                />
              );
            })}
            {(() => {
              if (!isCurrentChatStreaming || streamState.content !== '') return null;
              // For research messages the ResearchTimeline handles its own
              // pre-content loading state — suppress the generic dots.
              const last = messages[messages.length - 1];
              if (last?.role === 'assistant' && last.isResearch) return null;
              return (
                <div className="flex justify-start mb-4">
                  <StreamingDots phase={streamState.phase} />
                </div>
              );
            })()}
          </div>
        )}
      </div>
      <ChatComposer />
    </div>
  );
}
