import { useState, useRef, useCallback, useEffect } from 'react';
import { Send, Square, Search, Pause, Play, Sparkles, Clock, Pencil, X, AudioLines } from 'lucide-react';
import { toast } from 'sonner';
import { useAppStore, generateId, type QueuedChatMessage } from '../../lib/store';
import { streamChat, streamResearch } from '../../lib/sse';
import { apiFetch, createManagedAgent, fetchManagedAgents, fetchSavings, fetchSpeechHealth, sendAgentMessage } from '../../lib/api';
import { connectorFollowup, driveInventoryRequest, isAppUpdateRequest, isDirectWatchCommand, isIgrisUpdateStatusRequest, isLocalScriptCommand, normalizeConnectorQuery, planChatTask } from '../../lib/chat-actions';
import { formatErrorMarkdown, formatErrorText } from '../../lib/error-guide';
import { describeConnectedSources, describeDriveInventory, listConnectors, getSyncStatus } from '../../lib/connectors-api';
import { serializeToolCallArguments } from '../../lib/tool-call';
import {
  audioFromCompletionChunk,
  engineFromCompletionChunk,
  resolveChatEngine,
} from '../../lib/chat-telemetry';
import { MicButton } from './MicButton';
import { useSpeech } from '../../hooks/useSpeech';
import { useVoiceCommand } from '../../hooks/useVoiceCommand';
import { finishIgrisReply, IGRIS_REPLY_STYLE } from '../../lib/igris-reply';
import { isAssistantRename, renameAssistant } from '../../lib/chat-history';
import { recentChatContext, scopeChatTopic } from '../../lib/chat-topic';
import { useTtsStore } from '../../lib/tts';
import type {
  ChatMessage,
  MessageTelemetry,
  ResearchSearchTrace,
  ResearchSource,
  TokenUsage,
  ToolCallInfo,
} from '../../types';

// While Deep Research is toggled on, poll connected sources for sync
// progress so we can surface "Searching over N items — sync in progress"
// next to the toggle. Polling is gated on `enabled` so toggling DR off
// stops the network chatter immediately.
function useResearchCorpusSync(enabled: boolean): {
  syncing: boolean;
  itemsSynced: number;
} {
  const [state, setState] = useState({ syncing: false, itemsSynced: 0 });

  useEffect(() => {
    if (!enabled) {
      setState({ syncing: false, itemsSynced: 0 });
      return;
    }
    let cancelled = false;

    const poll = async () => {
      try {
        const list = await listConnectors();
        const connected = list.filter((c) => c.connected);
        if (connected.length === 0) {
          if (!cancelled) setState({ syncing: false, itemsSynced: 0 });
          return;
        }
        const results = await Promise.all(
          connected.map(async (c) => {
            try {
              return await getSyncStatus(c.connector_id);
            } catch {
              return null;
            }
          }),
        );
        let syncing = false;
        let itemsSynced = 0;
        for (const r of results) {
          if (!r) continue;
          if (r.state === 'syncing') syncing = true;
          itemsSynced += r.items_synced ?? 0;
        }
        if (!cancelled) setState({ syncing, itemsSynced });
      } catch {
        // Network blip — leave previous state intact.
      }
    };

    poll();
    const interval = setInterval(poll, 5000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [enabled]);

  return state;
}

export function InputArea() {
  const [input, setInput] = useState('');
  const [actionMode, setActionMode] = useState<'windows' | 'files' | 'auto'>('auto');
  const [autoSwitch, setAutoSwitch] = useState<boolean>(() => {
    try {
      return localStorage.getItem('igris-auto-switch') !== 'false';
    } catch {
      return true;
    }
  });
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const isMountedRef = useRef(true);
  const dispatchRef = useRef<((payload: {
    content: string;
    conversationId: string | null;
    actionMode: 'windows' | 'files' | 'auto';
    autoSwitch: boolean;
    deepResearch: boolean;
    speakReply?: boolean;
  }) => Promise<void>) | null>(null);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  const activeId = useAppStore((s) => s.activeId);
  const selectedModel = useAppStore((s) => s.selectedModel);
  const setSelectedModel = useAppStore((s) => s.setSelectedModel);
  const streamState = useAppStore((s) => s.streamState);
  const queuedMessages = useAppStore((s) => s.queuedMessages);
  const messages = useAppStore((s) => s.messages);
  const speechEnabled = useAppStore((s) => s.settings.speechEnabled);
  const voiceState = useTtsStore((s) => s.state);
  const maxTokens = useAppStore((s) => s.settings.maxTokens);
  const ultraShortReplies = useAppStore((s) => s.settings.ultraShortReplies);
  const temperature = useAppStore((s) => s.settings.temperature);
  const createConversation = useAppStore((s) => s.createConversation);
  const addMessage = useAppStore((s) => s.addMessage);
  const updateLastAssistant = useAppStore((s) => s.updateLastAssistant);
  const setStreamState = useAppStore((s) => s.setStreamState);
  const resetStream = useAppStore((s) => s.resetStream);
  const enqueueMessage = useAppStore((s) => s.enqueueMessage);
  const removeQueuedMessage = useAppStore((s) => s.removeQueuedMessage);
  const modelLoading = useAppStore((s) => s.modelLoading);
  const deepResearch = useAppStore((s) => s.deepResearch);
  const setDeepResearch = useAppStore((s) => s.setDeepResearch);
  const corpusSync = useResearchCorpusSync(deepResearch);
  const isCurrentChatStreaming = streamState.isStreaming && streamState.conversationId === activeId;
  const visibleQueuedMessages = queuedMessages.filter(
    (item) => item.conversationId === activeId || (item.conversationId === null && activeId === null),
  );

  const {
    state: speechState,
    error: speechError,
    available: speechAvailable,
    startRecording,
    stopRecording,
    cancelTranscription,
  } = useSpeech();

  // Abort in-flight stream when the user switches models mid-generation.
  // This prevents errors from trying to continue a stream with a stale model.
  const assistantName = useAppStore((s) => s.assistantName);
  const prevModelRef = useRef(selectedModel);
  useEffect(() => {
    if (prevModelRef.current !== selectedModel && streamState.isStreaming) {
      abortRef.current?.abort();
      if (timerRef.current) {
        clearInterval(timerRef.current);
        timerRef.current = null;
      }
      resetStream();
      abortRef.current = null;
    }
    prevModelRef.current = selectedModel;
  }, [selectedModel, streamState.isStreaming, resetStream]);

  const micDisabled = !speechEnabled || !speechAvailable || streamState.isStreaming;
  const micReason: 'not-enabled' | 'no-backend' | 'streaming' | undefined =
    !speechEnabled ? 'not-enabled'
    : !speechAvailable ? 'no-backend'
    : streamState.isStreaming ? 'streaming'
    : undefined;

  const stopVoice = useCallback(() => {
    const tts = useTtsStore.getState();
    const app = useAppStore.getState();
    const last = app.messages[app.messages.length - 1];
    const targetId = last?.role === 'assistant' ? last.id : undefined;
    if (targetId) tts.markAutoSpoken(targetId);
    tts.stop(targetId);
  }, []);

  useEffect(() => {
    const interrupt = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        cancelTranscription();
        stopVoice();
      }
    };
    window.addEventListener('keydown', interrupt);
    return () => window.removeEventListener('keydown', interrupt);
  }, [cancelTranscription, stopVoice]);

  useEffect(() => {
    if (speechError) {
      toast.error(formatErrorText(speechError, { area: 'speech' }), { duration: 10000 });
    }
  }, [speechError]);

  const handleMicClick = useCallback(async () => {
    if (speechState === 'recording') {
      try {
        const text = await stopRecording();
        if (text) {
          setInput((prev) => (prev ? prev + ' ' + text : text));
        }
      } catch {
        // Error is captured in useSpeech
      }
    } else {
      useTtsStore.getState().pause();
      await startRecording();
    }
  }, [speechState, startRecording, stopRecording]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 200) + 'px';
  }, [input]);

  const stopStreaming = useCallback(() => {
    abortRef.current?.abort();
    stopVoice();
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
    setStreamState({ phase: 'Stopping...' });
  }, [setStreamState, stopVoice]);

  const dispatchMessage = useCallback(async (payload: {
    content: string;
    conversationId: string | null;
    actionMode: 'windows' | 'files' | 'auto';
    autoSwitch: boolean;
    deepResearch: boolean;
    speakReply?: boolean;
  }) => {
    const content = payload.content.trim();
    const initialApp = useAppStore.getState();
    const currentSelectedModel = initialApp.selectedModel;
    if (!content || initialApp.streamState.isStreaming) return;
    if (isAssistantRename(content)) {
      const id = payload.conversationId ?? initialApp.activeId ?? createConversation();
      addMessage(id, { id: generateId(), role: 'user', content, timestamp: Date.now() });
      let reply: string;
      try {
        const name = await renameAssistant(content);
        useAppStore.getState().setAssistantName(name);
        reply = `You can call me ${name}.`;
      } catch (error) {
        reply = error instanceof Error ? error.message : 'Igris could not save the assistant name.';
      }
      addMessage(id, { id: generateId(), role: 'assistant', content: reply, timestamp: Date.now() });
      return;
    }
    const igrisStatusRequest = isIgrisUpdateStatusRequest(content);
    if (!currentSelectedModel && !igrisStatusRequest) {
      toast.error(formatErrorText('Pick a model first (⌘K)', { area: 'chat' }), { duration: 8000 });
      return;
    }
    const appModels = initialApp.models;
    const conversationId = payload.conversationId ?? initialApp.activeId;
    const history = initialApp.conversations.find((conversation) => conversation.id === conversationId)?.messages
      ?? (conversationId !== null && conversationId === initialApp.activeId ? initialApp.messages : []);
    const userMsg: ChatMessage = { id: generateId(), role: 'user', content, timestamp: Date.now() };
    const conversation = [...history, userMsg];
    const topic = scopeChatTopic(conversation);
    const previousRequest = topic.messages.slice(0, -1).reverse().find((message) => message.role === 'user')?.content;
    const routedContent = igrisStatusRequest ? content : connectorFollowup(topic.latestRequest ?? content, previousRequest);
    const routePlan = planChatTask(routedContent, {
      actionMode: igrisStatusRequest ? 'auto' : payload.actionMode,
      autoSwitch: payload.autoSwitch,
      deepResearch: payload.deepResearch,
      models: appModels,
      currentModel: currentSelectedModel,
    });
    const action = routePlan.action;
    const runResearch = routePlan.runResearch;
    const activeModel = routePlan.model || currentSelectedModel;

    // Sync the selected model before setting isStreaming: true so the
    // mid-stream model-switch guard does not abort this new request.
    if (activeModel && activeModel !== currentSelectedModel) {
      prevModelRef.current = activeModel;
      setSelectedModel(activeModel);
    }

    stopVoice();

    let convId = conversationId;
    if (!convId) {
      convId = createConversation(activeModel);
    }

    addMessage(convId, userMsg);

    const nameInstruction = `The user's saved assistant display name is ${JSON.stringify(initialApp.assistantName)}. Use that literal name when asked who you are. Never use it to address the user. This local personalization takes precedence over a default product name.`;
    const apiMessages = [
      { role: 'system' as const, content: nameInstruction },
      { role: 'system' as const, content: ultraShortReplies
        ? 'Answer in one ultra-short direct sentence or up to three tiny bullets unless detail is requested. Use task_manage for tasks and reminders.'
        : 'Give the shortest useful answer. Add detail when asked or needed. Use task_manage for tasks and reminders.' },
      { role: 'system' as const, content: 'Only say you performed an action when a tool verified it in this turn. For latest news, headlines, or current web facts, call the web_search tool directly (public web search has no privacy restrictions) and summarize the live headlines. Execute tasks using your tools directly; NEVER output manual step-by-step "how you can do this yourself" tutorials unless the user explicitly asks "how to". If a task cannot be performed or fails, report only what failed or is unavailable.' },
      { role: 'system' as const, content: 'Use task_manage watch_add when asked to monitor future YouTube uploads, Telegram channel posts, or messages from a particular sender in the personal Telegram inbox. Use watch_list and watch_remove to inspect or stop those subscriptions. Ask for the exact channel link, handle, or Telegram sender username when ambiguous. Never ask for credentials in chat. For other automatic briefing preferences use mute_updates or unmute_updates. For a timed "remind me" request save a reminder with task_manage and ask only for a missing topic or time.' },
      { role: 'system' as const, content: `${IGRIS_REPLY_STYLE} The short-answer limit applies to the result before the closing question.` },
      { role: 'system' as const, content: 'Answer the latest user request. A newly named subject replaces the previous subject. Use earlier turns only to resolve actual references. When searching, include the subject from the latest request and disregard results from an older subject. Ask for clarification if the new name is ambiguous.' },
      ...recentChatContext(conversation).map((m) => ({ role: m.role, content: m.id === userMsg.id ? routedContent : m.content })),
    ];

    const assistantMsg: ChatMessage = {
      id: generateId(),
      role: 'assistant',
      content: '',
      timestamp: Date.now(),
      isResearch: runResearch || undefined,
      speakReply: payload.speakReply || undefined,
    };
    addMessage(convId, assistantMsg);

    // Start streaming
    const startTime = Date.now();
    const timer = setInterval(() => {
      setStreamState({ elapsedMs: Date.now() - startTime });
    }, 100);
    timerRef.current = timer;

    const controller = new AbortController();
    abortRef.current = controller;

    let accumulatedContent = '';
    let usage: TokenUsage | undefined;
    let complexity: { score: number; tier: string; suggested_max_tokens: number } | undefined;
    let audioMeta: { url: string } | undefined;
    let routedEngine: string | undefined;
    const toolCalls: ToolCallInfo[] = [];
    const researchTraces: ResearchSearchTrace[] = [];
    const researchSourcesByRef = new Map<number, ResearchSource>();
    const flushSources = () =>
      Array.from(researchSourcesByRef.values()).sort((a, b) => a.ref - b.ref);
    let lastFlush = 0;
    let ttftMs: number | undefined;
    let wasAborted = false;
    let hadStreamError = false;

    setStreamState({
      conversationId: convId,
      assistantMessageId: assistantMsg.id,
      isStreaming: true,
      phase: payload.autoSwitch
        ? `Auto-routed: ${routePlan.reason}...`
        : action === 'files'
          ? 'Starting Files & Share Agent...'
          : action === 'windows'
            ? 'Starting Windows Operator...'
            : runResearch
              ? 'Researching...'
              : 'Generating...',
      elapsedMs: 0,
      activeToolCalls: [],
      content: '',
    });
    useAppStore.getState().addLogEntry({
      timestamp: Date.now(),
      level: 'info',
      category: 'chat',
      message: payload.autoSwitch
        ? `Auto Switch (${routePlan.reason}): "${content.slice(0, 70)}${content.length > 70 ? '...' : ''}"`
        : payload.deepResearch
          ? `Research: "${content.slice(0, 80)}${content.length > 80 ? '...' : ''}"`
          : `Request: "${content.slice(0, 80)}${content.length > 80 ? '...' : ''}" → ${activeModel}`,
    });

    const driveInventory = payload.actionMode === 'auto' ? driveInventoryRequest(content) : null;
    const directAppUpdate = payload.actionMode !== 'windows' && isAppUpdateRequest(content);
    const directScript = igrisStatusRequest || (payload.actionMode !== 'windows' && !directAppUpdate && isLocalScriptCommand(content));
    const directWatch = payload.actionMode === 'auto' && !directAppUpdate && !directScript && isDirectWatchCommand(content);
    try {
      let watchHandled = false;
      if (directWatch) {
        setStreamState({ phase: 'Updating activity watches...' });
        const resp = await apiFetch('/v1/tasks/watches/command', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: content }),
          signal: controller.signal,
        });
        if (resp.ok) {
          const data = await resp.json() as { handled?: boolean; reply?: string };
          if (data.handled && data.reply) {
            accumulatedContent = data.reply;
            watchHandled = true;
          }
        }
      }
      if (!watchHandled && directScript) {
        setStreamState({ phase: igrisStatusRequest ? 'Checking the running Igris build...' : 'Checking local scripts & jobs...' });
        const resp = await apiFetch('/v1/tasks/scripts/command', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Igris-Client': 'web' },
          body: JSON.stringify({ text: content }),
          signal: controller.signal,
        });
        if (resp.ok) {
          const data = await resp.json() as { handled?: boolean; reply?: string };
          if (data.handled && data.reply) {
            accumulatedContent = data.reply;
            watchHandled = true;
          } else if (igrisStatusRequest) {
            accumulatedContent = 'The running Igris backend could not report its build. Check Settings / About.';
            watchHandled = true;
          }
        } else {
          const errData = await resp.json().catch(() => ({})) as { detail?: string; message?: string };
          accumulatedContent = errData.detail || errData.message || `Local script/file command failed (HTTP ${resp.status}).`;
          watchHandled = true;
        }
      }
      if (watchHandled) {
        // Handled deterministically without invoking an LLM.
      } else if (directAppUpdate) {
        setStreamState({ phase: 'Starting Multifunction.bat option 2...' });
        const resp = await apiFetch('/v1/tasks/app-updates/run', {
          method: 'POST',
          headers: { 'X-Igris-Client': 'web' },
          signal: controller.signal,
        });
        const data = await resp.json().catch(() => ({})) as { message?: string; status?: string };
        if (!resp.ok) throw new Error(data.message || 'Could not start app updates.');
        accumulatedContent = data.message || `App update status: ${data.status || 'started'}.`;
      } else if (driveInventory) {
        setStreamState({ phase: 'Listing Google Drive folders...' });
        accumulatedContent = await describeDriveInventory(driveInventory.path, driveInventory.depth, controller.signal);
      } else if (routePlan.targetAgent === 'connectors') {
        setStreamState({ phase: 'Checking connected sources...' });
        const summary = await describeConnectedSources();
        controller.signal.throwIfAborted();
        accumulatedContent = summary;
      } else if (action) {
        const agents = await fetchManagedAgents(controller.signal);
        if (controller.signal.aborted) throw new DOMException('Action stopped', 'AbortError');
        let agent =
          action === 'files'
            ? agents.find((candidate) => (
                candidate.status !== 'archived' && (
                  candidate.name === 'Files & Share Agent' ||
                  (Array.isArray(candidate.config.tools) && candidate.config.tools.includes('file_explore'))
                )
              ))
            : agents.find((candidate) => (
                candidate.status !== 'archived' && candidate.config.desktop_actions === true
              ));
        if (!agent && action === 'files') {
          agent = await createManagedAgent({
            name: 'Files & Share Agent',
            template_id: 'laptop_files_agent',
            config: { model: activeModel },
          });
        }
        if (!agent) throw new Error(action === 'files' ? 'Files & Share Agent is not set up.' : 'Windows Operator is not set up.');
        await sendAgentMessage(agent.id, routedContent, 'immediate', {
          onContentDelta: (_, fullContent) => {
            if (!ttftMs) ttftMs = Date.now() - startTime;
            accumulatedContent = fullContent;
            setStreamState({ content: fullContent, phase: '' });
            updateLastAssistant(convId, fullContent, [...toolCalls]);
          },
          onToolCallStart: (info) => {
            toolCalls.push({ id: generateId(), tool: info.tool, arguments: info.arguments, status: 'running' });
            const phase = info.tool === 'windows_desktop' ? 'Windows action will wait if you are using the laptop...' : `Running ${info.tool}...`;
            setStreamState({ activeToolCalls: [...toolCalls], phase });
            updateLastAssistant(convId, accumulatedContent, [...toolCalls]);
          },
          onToolCallEnd: (info) => {
            const call = toolCalls.find((item) => item.tool === info.tool && item.status === 'running');
            if (!call) return;
            call.status = info.success ? 'success' : 'error';
            call.result = info.result;
            call.latency = info.latency;
            setStreamState({ activeToolCalls: [...toolCalls], phase: '' });
            updateLastAssistant(convId, accumulatedContent, [...toolCalls]);
          },
        }, controller.signal, activeModel);
      } else if (runResearch) {
        const query = normalizeConnectorQuery(routedContent);
        const connected = (await listConnectors()).filter((source) => source.connected);
        controller.signal.throwIfAborted();
        const sourceContext = connected.map((source) => `${source.display_name} (${source.connector_id}): ${source.chunks ?? 'unknown'} indexed chunks`).join('\n');
        const calendarQuery = /\bcalendar\b/i.test(query);
        const researchQuery = calendarQuery
          ? `${query}\nSearch synced Google Calendar (gcalendar) for the requested dates. Today is ${new Date().toLocaleDateString('en-CA')} in ${Intl.DateTimeFormat().resolvedOptions().timeZone}. Report only matching calendar entries and indicate when the synced data is insufficient.`
          : query;
        for await (const ev of streamResearch(
          `${researchQuery}\nConnected source inventory from the local API:\n${sourceContext || 'No sources report connected.'}\nSearch the requested sources before answering. Search each source separately for a broad overview. A search miss is not evidence that a connected source is inaccessible or empty. Report concrete matches, cite them, and state search failures precisely. Counts above are indexed chunks, not necessarily distinct documents. Drive entries containing only [File: name] and a MIME type are filename metadata, not extracted document text. If asked about their contents, identify the matching file and its link, and explain that its text has not been extracted. Never infer document contents or identity numbers from filenames or unrelated results.\n${IGRIS_REPLY_STYLE}`,
          activeModel,
          controller.signal,
        )) {
          if (ev.type === 'search_call') {
            const trace: ResearchSearchTrace = {
              id: generateId(),
              query: ev.arguments?.query ?? '',
              person: ev.arguments?.person,
              timeRange: ev.arguments?.time_range,
              status: 'pending',
            };
            researchTraces.push(trace);
            setStreamState({ phase: `Searching: ${trace.query}` });
            updateLastAssistant(
              convId,
              accumulatedContent,
              undefined,
              undefined,
              undefined,
              undefined,
              [...researchTraces],
              flushSources(),
            );
            useAppStore.getState().addLogEntry({
              timestamp: Date.now(),
              level: 'info',
              category: 'tool',
              message: `Search: "${trace.query}"${trace.person ? ` (person: ${trace.person})` : ''}`,
            });
          } else if (ev.type === 'search_result') {
            const pending = [...researchTraces].reverse().find((t) => t.status === 'pending');
            if (pending) {
              pending.status = 'complete';
              pending.numHits = ev.num_hits;
              pending.topTitles = ev.top_titles;
            }
            if (ev.sources) {
              for (const src of ev.sources) {
                if (src && typeof src.ref === 'number' && !researchSourcesByRef.has(src.ref)) {
                  researchSourcesByRef.set(src.ref, src);
                }
              }
            }
            updateLastAssistant(
              convId,
              accumulatedContent,
              undefined,
              undefined,
              undefined,
              undefined,
              [...researchTraces],
              flushSources(),
            );
          } else if (ev.type === 'synthesis') {
            if (calendarQuery && !flushSources().some((source) => source.source === 'gcalendar')) {
              accumulatedContent = 'I couldn’t verify any matching events in the synced Google Calendar data.';
              continue;
            }
            if (!ttftMs) ttftMs = Date.now() - startTime;
            accumulatedContent += ev.text;
            setStreamState({ content: accumulatedContent, phase: '' });
            const now = Date.now();
            if (now - lastFlush >= 80) {
              updateLastAssistant(
                convId,
                accumulatedContent,
                undefined,
                undefined,
                undefined,
                undefined,
                [...researchTraces],
                flushSources(),
              );
              lastFlush = now;
            }
          } else if (ev.type === 'system_metrics') {
            // Live GPU sample — feed straight to the System panel so Power
            // (W) and Energy (kJ) tick up in real time as the agent runs.
            useAppStore.getState().setLiveEnergy({
              power_w: ev.power_w,
              energy_j: ev.energy_j,
              duration_s: ev.duration_s,
            });
          } else if (ev.type === 'error') {
            hadStreamError = true;
            // Backend setup/worker failure (Ollama down, planner model
            // missing, KnowledgeStore locked, etc.). Without surfacing the
            // cause and fix, the user cannot self-diagnose.
            const msg = ev.message || 'Research failed (no detail provided)';
            const mdErr = formatErrorMarkdown(msg, { area: 'research', model: activeModel });
            const compactErr = formatErrorText(msg, { area: 'research', model: activeModel });
            accumulatedContent = accumulatedContent
              ? `${accumulatedContent}\n\n${mdErr}`
              : mdErr;
            setStreamState({ content: accumulatedContent, phase: '' });
            useAppStore.getState().addLogEntry({
              timestamp: Date.now(),
              level: 'error',
              category: 'chat',
              message: `Deep Research error: ${compactErr}`,
            });
            toast.error(compactErr, { duration: 10000 });
          } else if (ev.type === 'done') {
            if (ev.usage) {
              usage = {
                prompt_tokens: ev.usage.prompt_tokens ?? 0,
                completion_tokens: ev.usage.completion_tokens ?? 0,
                total_tokens:
                  ev.usage.total_tokens ??
                  (ev.usage.prompt_tokens ?? 0) +
                    (ev.usage.completion_tokens ?? 0),
              };
              // Optimistically roll this research turn into the session
              // counters so the Session panel updates the moment the
              // stream finishes, regardless of how /v1/savings aggregates
              // research telemetry server-side.
              useAppStore.getState().incrementSavings(usage);
            }
            // Hold the final live numbers visible for a beat so the panel
            // doesn't flash to 0 between the SSE close and the next
            // /v1/telemetry/energy poll picking up the persisted record.
            window.setTimeout(() => {
              useAppStore.getState().setLiveEnergy(null);
            }, 1500);
            break;
          }
        }
      } else {
      const wantsDetail = /\b(?:detail|explain|elaborate|step[- ]by[- ]step|full\s+list|long|code|script|compare)\b/i.test(content);
      const chatMaxTokens = ultraShortReplies && !wantsDetail && routePlan.taskKind !== 'coding'
        ? Math.min(maxTokens, 192)
        : maxTokens;
      for await (const sseEvent of streamChat(
        { model: activeModel, messages: apiMessages, stream: true, temperature, max_tokens: chatMaxTokens },
        controller.signal,
      )) {
        const eventName = sseEvent.event;

        if (eventName === 'agent_turn_start') {
          setStreamState({ phase: 'Agent thinking...' });
        } else if (eventName === 'inference_start') {
          setStreamState({ phase: 'Generating...' });
          useAppStore.getState().addLogEntry({
            timestamp: Date.now(), level: 'info', category: 'chat',
            message: `Generating with ${activeModel}...`,
          });
        } else if (eventName === 'tool_call_start') {
          try {
            const data = JSON.parse(sseEvent.data);
            const tc: ToolCallInfo = {
              id: generateId(),
              tool: data.tool,
              arguments: serializeToolCallArguments(data.arguments),
              status: 'running',
            };
            toolCalls.push(tc);
            setStreamState({
              phase: `Calling ${data.tool}...`,
              activeToolCalls: [...toolCalls],
            });
            updateLastAssistant(convId, accumulatedContent, [...toolCalls]);
            useAppStore.getState().addLogEntry({
              timestamp: Date.now(), level: 'info', category: 'tool',
              message: `Calling ${data.tool}(${serializeToolCallArguments(data.arguments)})`,
            });
          } catch {}
        } else if (eventName === 'error') {
          let errDetail = sseEvent.data;
          try {
            const parsed = JSON.parse(sseEvent.data) as { error?: { message?: string }; detail?: string; message?: string };
            errDetail = parsed.error?.message || parsed.detail || parsed.message || sseEvent.data;
          } catch {}
          throw new Error(errDetail || 'Chat stream error');
        } else if (eventName === 'tool_call_end') {
          try {
            const data = JSON.parse(sseEvent.data);
            const tc = toolCalls.find(
              (t) => t.tool === data.tool && t.status === 'running',
            );
            if (tc) {
              tc.status = data.success ? 'success' : 'error';
              tc.latency = data.latency;
              tc.result = data.result;
              if (!data.success) {
                useAppStore.getState().addLogEntry({
                  timestamp: Date.now(),
                  level: 'error',
                  category: 'tool',
                  message: `Tool ${data.tool} error: ${formatErrorText(data.result || 'Tool execution failed', { area: 'tool' })}`,
                });
              }
            }
            setStreamState({
              phase: 'Generating...',
              activeToolCalls: [...toolCalls],
            });
            updateLastAssistant(convId, accumulatedContent, [...toolCalls]);
          } catch {}
        } else {
          let data: any = null;
          try {
            data = JSON.parse(sseEvent.data);
          } catch {}
          if (data?.error) {
            const errMsg = typeof data.error === 'string' ? data.error : data.error?.message || JSON.stringify(data.error);
            throw new Error(errMsg);
          }
          if (data) {
            const delta = data.choices?.[0]?.delta;
            if (data.usage) usage = data.usage;
            if (data.complexity) complexity = data.complexity;
            audioMeta = audioFromCompletionChunk(data) ?? audioMeta;
            routedEngine = engineFromCompletionChunk(data) ?? routedEngine;
            if (delta?.content) {
              if (!ttftMs) ttftMs = Date.now() - startTime;
              accumulatedContent += delta.content;
              setStreamState({ content: accumulatedContent, phase: '' });

              const now = Date.now();
              if (now - lastFlush >= 80) {
                updateLastAssistant(
                  convId,
                  accumulatedContent,
                  toolCalls.length > 0 ? [...toolCalls] : undefined,
                );
                lastFlush = now;
              }
            }
            if (data.choices?.[0]?.finish_reason === 'stop') break;
          }
        }
      }
      }
    } catch (err: any) {
      if (err.name === 'AbortError' || controller.signal.aborted) {
        wasAborted = true;
        // User cancelled or model switch — keep whatever was accumulated
        if (!accumulatedContent) accumulatedContent = action ? '(Task stopped)' : '(Generation stopped)';
      } else {
        hadStreamError = true;
        const errArea = action ? 'agent' : runResearch ? 'research' : 'chat';
        const errCtx = {
          area: errArea,
          model: activeModel,
          agentName: action === 'files' ? 'Files & Share Agent' : action ? 'Windows Operator' : undefined,
        } as const;
        const clarifiedMd = formatErrorMarkdown(err, errCtx);
        const clarifiedText = formatErrorText(err, errCtx);
        accumulatedContent = accumulatedContent
          ? `${accumulatedContent}\n\n${clarifiedMd}`
          : clarifiedMd;
        useAppStore.getState().addLogEntry({
          timestamp: Date.now(), level: 'error', category: 'chat',
          message: `Stream error: ${clarifiedText}`,
        });
        toast.error(clarifiedText, { duration: 10000 });
      }
      // If we tore out mid-research, make sure the live System panel
      // numbers don't get stuck on the last sample.
      useAppStore.getState().setLiveEnergy(null);
    } finally {
      if (!accumulatedContent) {
        accumulatedContent = formatErrorMarkdown('No response was generated. Please try again.', {
          area: action ? 'agent' : runResearch ? 'research' : 'chat',
          model: activeModel,
        });
      } else if (!controller.signal.aborted && !wasAborted && !hadStreamError) {
        accumulatedContent = finishIgrisReply(accumulatedContent, content, routePlan, Boolean(driveInventory));
      }
      const totalMs = Date.now() - startTime;
      const appState = useAppStore.getState();
      const selectedOwner = appState.models.find((m) => m.id === activeModel)?.owned_by;
      const engineLabel = resolveChatEngine({
        routedEngine,
        serverEngine: appState.serverInfo?.engine,
        selectedModel: activeModel,
        selectedOwner,
      });
      const telemetry: MessageTelemetry = {
        engine: engineLabel,
        model_id: activeModel,
        total_ms: totalMs,
        ttft_ms: ttftMs,
        tokens_per_sec: usage?.completion_tokens
          ? usage.completion_tokens / (totalMs / 1000)
          : undefined,
        complexity_score: complexity?.score,
        complexity_tier: complexity?.tier,
        suggested_max_tokens: complexity?.suggested_max_tokens,
      };
      // audioMeta comes from the completion itself, above: the server sets it
      // only when this run produced audio.

      updateLastAssistant(
        convId,
        accumulatedContent,
        toolCalls.length > 0 ? toolCalls : undefined,
        usage,
        telemetry,
        audioMeta,
        researchTraces.length > 0 ? researchTraces : undefined,
        researchSourcesByRef.size > 0 ? flushSources() : undefined,
      );
      if (timerRef.current) {
        clearInterval(timerRef.current);
        timerRef.current = null;
      }
      resetStream();
      useAppStore.getState().addLogEntry({
        timestamp: Date.now(), level: 'info', category: 'chat',
        message: `Response: ${accumulatedContent.length} chars`,
      });
      abortRef.current = null;

      // Research path updates session counters optimistically from the
      // `done` event's usage payload — re-fetching here would overwrite
      // it with a potentially stale snapshot if the server's research
      // telemetry hasn't been merged into /v1/savings yet.
      if (!runResearch && !action) {
        fetchSavings()
          .then((data) => useAppStore.getState().setSavings(data))
          .catch(() => {});
      }

      if (isMountedRef.current && !wasAborted && !hadStreamError && !controller.signal.aborted) {
        const nextQueued = useAppStore.getState().shiftQueuedMessage(convId);
        if (nextQueued) {
          window.setTimeout(() => {
            if (isMountedRef.current && !useAppStore.getState().streamState.isStreaming) {
              void dispatchRef.current?.({
                content: nextQueued.content,
                conversationId: nextQueued.conversationId,
                actionMode: nextQueued.actionMode,
                autoSwitch: nextQueued.autoSwitch,
                deepResearch: nextQueued.deepResearch,
                speakReply: nextQueued.speakReply,
              });
            }
          }, 0);
        }
      }
    }
  }, [
    setSelectedModel,
    createConversation,
    addMessage,
    updateLastAssistant,
    setStreamState,
    resetStream,
    temperature,
    maxTokens,
    stopVoice,
  ]);

  dispatchRef.current = dispatchMessage;

  const submitMessage = useCallback(async (raw: string, clearDraft = false, speakReply = false) => {
    const content = raw.trim();
    if (!content || modelLoading) return;
    const appState = useAppStore.getState();
    if (!appState.selectedModel && !isAssistantRename(content) && !isIgrisUpdateStatusRequest(content)) {
      toast.error(formatErrorText('Pick a model first (⌘K)', { area: 'chat' }), { duration: 8000 });
      return;
    }

    if (appState.streamState.isStreaming) {
      enqueueMessage({
        id: generateId(),
        conversationId: appState.activeId,
        content,
        actionMode,
        autoSwitch,
        deepResearch,
        speakReply,
        queuedAt: Date.now(),
      });
      if (clearDraft) setInput('');
      return;
    }

    if (clearDraft) setInput('');
    await dispatchMessage({
      content,
      conversationId: appState.activeId,
      actionMode,
      autoSwitch,
      deepResearch,
      speakReply,
    });
  }, [modelLoading, actionMode, autoSwitch, deepResearch, enqueueMessage, dispatchMessage]);

  const sendMessage = () => submitMessage(input, true);
  const needsModel = !selectedModel && !isAssistantRename(input.trim()) && !isIgrisUpdateStatusRequest(input);
  const voiceCommand = useVoiceCommand({
    unavailable: !speechEnabled ? 'Enable Speech-to-Text in Settings first.'
      : modelLoading || streamState.isStreaming || speechState !== 'idle' ? 'Igris is busy.'
      : null,
    start: async () => {
      if (!speechAvailable && !(await fetchSpeechHealth().catch(() => null))?.available) {
        toast.info('Speech-to-text is unavailable.');
        return false;
      }
      stopVoice();
      return startRecording();
    },
    stop: stopRecording,
    submit: (text) => submitMessage(text, false, true),
    draft: (text) => setInput((previous) => previous ? `${previous} ${text}` : text),
  });

  const sendQueuedNow = useCallback(
    async (item: QueuedChatMessage) => {
      if (useAppStore.getState().streamState.isStreaming || modelLoading) return;
      removeQueuedMessage(item.id);
      await dispatchMessage({
        content: item.content,
        conversationId: item.conversationId,
        actionMode: item.actionMode,
        autoSwitch: item.autoSwitch,
        deepResearch: item.deepResearch,
        speakReply: item.speakReply,
      });
    },
    [modelLoading, removeQueuedMessage, dispatchMessage],
  );

  const editQueuedItem = useCallback(
    (item: QueuedChatMessage) => {
      removeQueuedMessage(item.id);
      setInput((prev) => (prev.trim() ? `${item.content}\n${prev}` : item.content));
      textareaRef.current?.focus();
    },
    [removeQueuedMessage],
  );

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      sendMessage();
    }
  };

  return (
    <div className="px-3 sm:px-4 pb-3 sm:pb-4 pt-2 min-w-0" style={{ maxWidth: 'var(--chat-max-width)', margin: '0 auto', width: '100%' }}>
      <div className="mb-2 flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
          <select
            aria-label="Action target"
            value={actionMode}
            onChange={(event) => setActionMode(event.target.value as typeof actionMode)}
            disabled={modelLoading}
            className="rounded-full border px-2 py-1 text-xs max-w-full min-w-0"
            style={{ background: 'var(--color-bg)', color: 'var(--color-text)', borderColor: 'var(--color-border)' }}
          >
            <option value="auto">Auto</option>
            <option value="windows">Windows Desktop</option>
            <option value="files">Files &amp; Share</option>
          </select>
          <button
            type="button"
            onClick={() => {
              const next = !autoSwitch;
              setAutoSwitch(next);
              try {
                localStorage.setItem('igris-auto-switch', String(next));
              } catch {}
            }}
            disabled={modelLoading}
            aria-pressed={autoSwitch}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs transition-colors cursor-pointer disabled:cursor-default disabled:opacity-50"
            style={{
              background: autoSwitch ? 'var(--color-accent-subtle)' : 'transparent',
              border: `1px solid ${autoSwitch ? 'var(--color-accent)' : 'var(--color-border)'}`,
              color: autoSwitch ? 'var(--color-accent)' : 'var(--color-text-tertiary)',
            }}
            title={
              autoSwitch
                ? 'Auto Switch: on (selects best agent & model for each task/app)'
                : 'Auto Switch: off (uses selected model manually)'
            }
          >
            <Sparkles size={12} />
            Auto Switch
          </button>
          <button
            type="button"
            onClick={() => setDeepResearch(!deepResearch)}
            disabled={modelLoading}
            aria-pressed={deepResearch}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs transition-colors cursor-pointer disabled:cursor-default disabled:opacity-50"
            style={{
              background: deepResearch ? 'var(--color-accent-subtle)' : 'transparent',
              border: `1px solid ${deepResearch ? 'var(--color-accent)' : 'var(--color-border)'}`,
              color: deepResearch ? 'var(--color-accent)' : 'var(--color-text-tertiary)',
            }}
            title={deepResearch ? 'Deep Research: on' : 'Deep Research: off'}
          >
            <Search size={12} />
            Deep Research
          </button>
        </div>
        {deepResearch && corpusSync.syncing && corpusSync.itemsSynced > 0 && (
          <div
            className="text-[11px] leading-snug"
            style={{ color: 'var(--color-text-tertiary)' }}
          >
            Searching over{' '}
            <span key={corpusSync.itemsSynced} className="sync-bump" style={{ color: 'var(--color-text-secondary)' }}>
              {corpusSync.itemsSynced.toLocaleString()}
            </span>{' '}
            items — sync in progress, results will improve as more data is indexed.
          </div>
        )}
      </div>
      {visibleQueuedMessages.length > 0 && (
        <div
          className="mb-2 flex flex-col gap-1.5"
          aria-label="Queued messages"
        >
          {visibleQueuedMessages.map((item, idx) => (
            <div
              key={item.id}
              className="flex items-center gap-2 rounded-xl px-3 py-1.5 text-xs"
              style={{
                background: 'var(--color-bg-secondary)',
                border: '1px solid var(--color-border)',
                color: 'var(--color-text)',
              }}
            >
              <span
                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md font-medium shrink-0"
                style={{
                  background: 'var(--color-accent-subtle)',
                  color: 'var(--color-accent)',
                }}
              >
                <Clock size={11} aria-hidden />
                {visibleQueuedMessages.length > 1 ? `Queued #${idx + 1}` : 'Queued'}
              </span>
              <span className="flex-1 min-w-0 truncate" title={item.content}>
                {item.content}
              </span>
              {!streamState.isStreaming && (
                <button
                  type="button"
                  onClick={() => sendQueuedNow(item)}
                  disabled={modelLoading || !selectedModel}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-medium cursor-pointer shrink-0 disabled:opacity-40"
                  style={{
                    background: 'var(--color-accent)',
                    color: 'var(--color-on-accent)',
                  }}
                  title="Send now"
                  aria-label="Send queued message now"
                >
                  <Send size={11} aria-hidden />
                  Send
                </button>
              )}
              <button
                type="button"
                onClick={() => editQueuedItem(item)}
                className="p-1 rounded-md cursor-pointer shrink-0 hover:opacity-80"
                style={{ color: 'var(--color-text-secondary)' }}
                title="Edit queued message"
                aria-label="Edit queued message"
              >
                <Pencil size={12} aria-hidden />
              </button>
              <button
                type="button"
                onClick={() => removeQueuedMessage(item.id)}
                className="p-1 rounded-md cursor-pointer shrink-0 hover:opacity-80"
                style={{ color: 'var(--color-text-tertiary)' }}
                title="Remove queued message"
                aria-label="Remove queued message"
              >
                <X size={12} aria-hidden />
              </button>
            </div>
          ))}
        </div>
      )}
      <div
        className="flex items-end gap-1.5 sm:gap-2 rounded-2xl px-3 sm:px-4 py-2 sm:py-3 transition-shadow min-w-0"
        style={{
          background: 'var(--color-input-bg)',
          border: '1px solid var(--color-input-border)',
          boxShadow: 'var(--shadow-sm)',
        }}
      >
        <textarea
          ref={textareaRef}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={handleKeyDown}
          placeholder={
            !selectedModel
              ? 'Pick a model first (⌘K)...'
              : streamState.isStreaming
                ? 'Type next message to queue (sends when output finishes)...'
                : `Message ${assistantName}...`
          }
          rows={1}
          className="flex-1 min-w-0 bg-transparent outline-none resize-none text-sm leading-relaxed"
          style={{ color: 'var(--color-text)', maxHeight: '200px' }}
          disabled={modelLoading}
        />
        {voiceState !== 'idle' && (
          <button
            type="button"
            onClick={() => {
              const tts = useTtsStore.getState();
              if (voiceState === 'paused') tts.resume();
              else tts.pause();
            }}
            disabled={voiceState === 'paused' && speechState !== 'idle'}
            className="p-2 rounded-xl shrink-0 cursor-pointer"
            style={{ color: 'var(--color-text-secondary)' }}
            aria-label={voiceState === 'paused' ? 'Resume voice' : 'Pause voice'}
            title={voiceState === 'paused' ? 'Resume from this sentence' : 'Pause voice (Esc)'}
          >
            {voiceState === 'paused' ? <Play size={16} aria-hidden /> : <Pause size={16} aria-hidden />}
          </button>
        )}
        <div className="flex items-center gap-1 shrink-0">
          {!isCurrentChatStreaming && (
            <MicButton
              state={speechState}
              onClick={() => {
                if (voiceCommand.isActive()) void voiceCommand.toggle();
                else void handleMicClick();
              }}
              disabled={micDisabled}
              reason={micReason}
            />
          )}
          {speechState === 'transcribing' && (
            <button type="button" className="px-2 text-xs underline cursor-pointer" onClick={cancelTranscription}>
              Cancel transcription
            </button>
          )}
          {speechEnabled && !isCurrentChatStreaming && (
            <button type="button" className="p-2 rounded-xl cursor-pointer disabled:opacity-40"
              style={{ color: 'var(--color-text-secondary)' }}
              disabled={speechState === 'transcribing' || (speechState === 'recording' && !voiceCommand.isActive())}
              aria-label={voiceCommand.isActive() ? 'Finish voice command' : 'Start voice command'}
              title={voiceCommand.isActive() ? 'Finish voice command' : 'Speak a command and send after a pause'}
              onClick={() => void voiceCommand.toggle()}
            >
              <AudioLines size={16} aria-hidden />
            </button>
          )}
          {(!isCurrentChatStreaming || input.trim().length > 0) && (
            <button
              type="button"
              onClick={sendMessage}
              disabled={!input.trim() || modelLoading || needsModel}
              title={
                needsModel
                  ? 'Pick a model first (⌘K)'
                  : streamState.isStreaming
                    ? 'Queue message (sends when current output finishes)'
                    : 'Send message'
              }
              aria-label={streamState.isStreaming ? 'Queue message' : 'Send message'}
              className="p-2 rounded-xl transition-colors shrink-0 cursor-pointer disabled:opacity-30 disabled:cursor-default"
              style={{
                background: input.trim() ? 'var(--color-accent)' : 'var(--color-bg-tertiary)',
                color: input.trim() ? 'white' : 'var(--color-text-tertiary)',
              }}
            >
              <Send size={16} />
            </button>
          )}
          {isCurrentChatStreaming && (
            <button
              type="button"
              onClick={stopStreaming}
              className="p-2 rounded-xl transition-colors shrink-0 cursor-pointer"
              style={{ background: 'var(--color-error)', color: 'var(--color-on-accent)' }}
              title="Stop current task or reply"
              aria-label="Stop current task or reply"
            >
              <Square size={16} />
            </button>
          )}
        </div>
      </div>
      <div className="flex items-center justify-center mt-2 text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
        <span>
          <kbd className="font-mono">Enter</kbd> {streamState.isStreaming ? 'to queue' : 'to send'} &middot;{' '}
          <kbd className="font-mono">Shift+Enter</kbd> for new line
        </span>
      </div>
    </div>
  );
}
