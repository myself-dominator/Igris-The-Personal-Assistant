import { create } from 'zustand';
import type {
  Conversation,
  ChatMessage,
  LiveEnergyMetrics,
  LogEntry,
  ModelInfo,
  MessageTelemetry,
  ResearchSearchTrace,
  ResearchSource,
  SavingsData,
  ServerInfo,
  StreamState,
  ToolCallInfo,
  TokenUsage,
} from '../types';
import type { ManagedAgent } from './api';
import { isEmbedOnlyModel } from './model-capabilities';
import { serializeToolCallArguments } from './tool-call';
import { createChatSync } from './chat-history';

export interface CachedConnector {
  connector_id: string;
  display_name: string;
  connected: boolean;
  chunks: number;
  auth_type: string;
}

export interface QueuedChatMessage {
  id: string;
  conversationId: string | null;
  content: string;
  actionMode: 'windows' | 'files' | 'auto';
  autoSwitch: boolean;
  deepResearch: boolean;
  speakReply?: boolean;
  queuedAt: number;
}

export interface AgentEvent {
  type: string;
  timestamp: number;
  data: Record<string, unknown>;
}

// �� localStorage persistence ������������������������������������������

const CONVERSATIONS_KEY = 'igris-conversations';
const SETTINGS_KEY = 'igris-settings';
const OPTIN_KEY = 'igris-optin';
const OPTIN_NAME_KEY = 'igris-display-name';
const OPTIN_EMAIL_KEY = 'igris-email';
const OPTIN_ANONID_KEY = 'igris-anon-id';
const DESKTOP_LOG_KEY = 'igris-desktop-activity';
const DAY_MS = 86_400_000;
const MAX_LOG_ENTRIES = 5000;

type LogRetention = 7 | 30;

function recentLogs(entries: LogEntry[], retention: LogRetention, now = Date.now()) {
  return entries.filter((entry) => entry.timestamp >= now - retention * DAY_MS).slice(-MAX_LOG_ENTRIES);
}

function loadDesktopLogs(): { logEntries: LogEntry[]; logRetention: LogRetention } {
  try {
    const saved = JSON.parse(localStorage.getItem(DESKTOP_LOG_KEY) ?? '{}');
    const logRetention = saved.logRetention === 30 ? 30 : 7;
    const logEntries = Array.isArray(saved.logEntries)
      ? saved.logEntries.filter((entry: LogEntry | null) => entry && Number.isFinite(entry.timestamp)
        && typeof entry.message === 'string' && typeof entry.category === 'string')
      : [];
    return { logEntries: recentLogs(logEntries, logRetention), logRetention };
  } catch {
    return { logEntries: [], logRetention: 7 };
  }
}

function saveDesktopLogs(logEntries: LogEntry[], logRetention: LogRetention) {
  const activity = { logEntries, logRetention };
  try {
    localStorage.setItem(DESKTOP_LOG_KEY, JSON.stringify(activity));
  } catch {
    // Keep the activity available in this session when disk storage is full.
  }
  return activity;
}

interface ConversationStore {
  version: 1;
  conversations: Record<string, Conversation>;
  activeId: string | null;
}

function generateId(): string {
  return Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
}

function loadConversations(): ConversationStore {
  try {
    const raw = localStorage.getItem(CONVERSATIONS_KEY);
    if (!raw) return { version: 1, conversations: {}, activeId: null };
    const parsed = JSON.parse(raw);
    if (parsed.version === 1) {
      let repaired = false;
      for (const conversation of Object.values(parsed.conversations ?? {}) as Conversation[]) {
        for (const message of conversation.messages ?? []) {
          for (const toolCall of message.toolCalls ?? []) {
            const argumentsText = serializeToolCallArguments(toolCall.arguments);
            if (argumentsText !== toolCall.arguments) {
              toolCall.arguments = argumentsText;
              repaired = true;
            }
          }
        }
      }
      if (repaired) {
        try {
          localStorage.setItem(CONVERSATIONS_KEY, JSON.stringify(parsed));
        } catch {
          // Keep the repaired conversations usable in memory when storage is
          // read-only or full. A failed best-effort writeback must not make
          // otherwise readable conversation history disappear from the UI.
        }
      }
      return parsed;
    }
    return { version: 1, conversations: {}, activeId: null };
  } catch {
    return { version: 1, conversations: {}, activeId: null };
  }
}

function saveConversations(store: ConversationStore): void {
  try {
    localStorage.setItem(CONVERSATIONS_KEY, JSON.stringify(store));
  } catch {
    // A full browser cache must not prevent rendering backend history.
  }
}

export type ThemeMode = 'dark';

interface Settings {
  theme: ThemeMode;
  apiUrl: string;
  // Local server API key (IGRIS_API_KEY). Sent as a Bearer token on
  // /v1 + /api requests so a key-protected `igris serve` doesn't 401 the
  // frontend (#266). Empty = no auth header (keyless local default).
  apiKey: string;
  fontSize: 'small' | 'default' | 'large';
  defaultModel: string;
  defaultAgent: string;
  temperature: number;
  maxTokens: number;
  speechEnabled: boolean;
  transcriptionModel: string;
  voicePauseMs: number;
  voiceShortcut?: string;
  voiceOutputEnabled: boolean;
  voiceAutoplay: boolean;
  ultraShortReplies: boolean;
  // IANA time zone for dates in answers; '' = this device's zone.
  timeZone: string;
}

export function loadSettings(): Settings {
  const defaults: Settings = {
    theme: 'dark',
    apiUrl: '',
    apiKey: '',
    fontSize: 'default',
    defaultModel: '',
    defaultAgent: '',
    temperature: 0.7,
    maxTokens: 4096,
    speechEnabled: false,
    transcriptionModel: '',
    voicePauseMs: 450,
    voiceOutputEnabled: false,
    voiceAutoplay: false,
    ultraShortReplies: true,
    timeZone: '',
  };
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (!raw) return defaults;
    const parsed = { ...defaults, ...JSON.parse(raw), theme: 'dark' as const };
    if (parsed.defaultModel === 'qwen3.5:4b-q4_K_M' || parsed.defaultModel === 'qwen3.5:9b') {
      parsed.defaultModel = 'qwen3.5:4b';
    }
    return parsed;
  } catch {
    return defaults;
  }
}

function saveSettings(settings: Settings): void {
  localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
}

// �� Store �������������������������������������������������������������

const INITIAL_STREAM: StreamState = {
  conversationId: null,
  isStreaming: false,
  phase: '',
  elapsedMs: 0,
  activeToolCalls: [],
  content: '',
};

interface AppState {
  // Conversations
  assistantName: string;
  setAssistantName: (name: string) => void;
  syncConversations: () => Promise<void>;
  shareImportedConversations: () => void;
  clearConversations: () => Promise<void>;
  conversations: Conversation[];
  activeId: string | null;
  messages: ChatMessage[];
  streamState: StreamState;
  queuedMessages: QueuedChatMessage[];

  // Models & server
  models: ModelInfo[];
  modelsLoading: boolean;
  selectedModel: string;
  serverInfo: ServerInfo | null;
  savings: SavingsData | null;

  // Settings
  settings: Settings;

  // Command palette
  commandPaletteOpen: boolean;

  // Sidebar
  sidebarOpen: boolean;

  // System panel
  systemPanelOpen: boolean;

  // Opt-in sharing
  optInEnabled: boolean;
  optInDisplayName: string;
  optInEmail: string;
  optInAnonId: string;
  optInModalOpen: boolean;

  // Actions: conversations
  loadConversations: () => void;
  importOverlayConversation: () => Promise<void>;
  createConversation: (model?: string) => string;
  selectConversation: (id: string) => void;
  deleteConversation: (id: string) => void;
  loadMessages: (conversationId: string | null) => void;
  addMessage: (conversationId: string, message: ChatMessage) => void;
  updateLastAssistant: (
    conversationId: string,
    content: string,
    toolCalls?: ToolCallInfo[],
    usage?: TokenUsage,
    telemetry?: MessageTelemetry,
    audio?: { url: string },
    researchTraces?: ResearchSearchTrace[],
    researchSources?: ResearchSource[],
  ) => void;
  setStreamState: (state: Partial<StreamState>) => void;
  resetStream: () => void;
  enqueueMessage: (item: QueuedChatMessage) => void;
  removeQueuedMessage: (id: string) => void;
  shiftQueuedMessage: (conversationId?: string | null) => QueuedChatMessage | undefined;

  // Deep Research toggle
  deepResearch: boolean;
  setDeepResearch: (on: boolean) => void;

  // Actions: models & server
  setModels: (models: ModelInfo[]) => void;
  setModelsLoading: (loading: boolean) => void;
  setSelectedModel: (model: string) => void;
  setServerInfo: (info: ServerInfo | null) => void;
  setSavings: (data: SavingsData | null) => void;
  incrementSavings: (usage: TokenUsage) => void;

  // Live GPU metrics - streamed from /api/research system_metrics events.
  // When non-null, the System panel renders this instead of polled values
  // so Power (W) and Energy (kJ) update in real time during a research run.
  liveEnergy: LiveEnergyMetrics | null;
  setLiveEnergy: (data: LiveEnergyMetrics | null) => void;

  // Actions: settings
  updateSettings: (partial: Partial<Settings>) => void;

  // Actions: UI
  setCommandPaletteOpen: (open: boolean) => void;
  toggleSidebar: () => void;
  setSidebarOpen: (open: boolean) => void;
  toggleSystemPanel: () => void;
  setSystemPanelOpen: (open: boolean) => void;

  // Data sources (cached between visits to avoid empty-state flicker)
  cachedConnectors: CachedConnector[] | null;
  setCachedConnectors: (list: CachedConnector[] | null) => void;

  // Agents
  managedAgents: ManagedAgent[];
  managedAgentsLoading: boolean;
  selectedAgentId: string | null;

  // Actions: agents
  setManagedAgents: (agents: ManagedAgent[]) => void;
  setManagedAgentsLoading: (loading: boolean) => void;
  setSelectedAgentId: (id: string | null) => void;

  // Agent events (live stream)
  agentEvents: AgentEvent[];
  addAgentEvent: (event: AgentEvent) => void;
  clearAgentEvents: () => void;

  // Actions: opt-in sharing
  setOptIn: (enabled: boolean, displayName: string, email: string) => void;
  setOptInModalOpen: (open: boolean) => void;

  // Logs
  logEntries: LogEntry[];
  logRetention: LogRetention;
  setLogRetention: (retention: LogRetention) => void;
  pruneLogs: () => void;
  addLogEntry: (entry: LogEntry) => void;
  clearLogs: () => void;

  // Model loading
  modelLoading: boolean;
  setModelLoading: (loading: boolean) => void;
}

export const useAppStore = create<AppState>((set, get) => {
  const initial = loadConversations();
  const convList = Object.values(initial.conversations).sort(
    (a, b) => b.updatedAt - a.updatedAt,
  );

  let lastDraftWrite = 0;
  const currentConversations = () => {
    const cache = loadConversations();
    const state = get();
    for (const conversation of state.conversations) {
      const durable = cache.conversations[conversation.id];
      if (!durable || conversation.updatedAt > durable.updatedAt) {
        cache.conversations[conversation.id] = conversation;
      }
    }
    cache.activeId = state.activeId;
    return cache;
  };
  const sync = createChatSync(() => get().conversations, (changes, assistantName) => {
    if (!changes.length) {
      if (get().assistantName !== assistantName) set({ assistantName });
      return;
    }
    const local = currentConversations();
    const state = get();
    for (const { id, conversation } of changes) {
      if (!conversation) {
        delete local.conversations[id];
        continue;
      }
      const draft = state.conversations.find(item => item.id === id);
      const messages = new Map(conversation.messages.map(turn => [turn.id, turn]));
      for (const turn of draft?.messages ?? []) {
        if (!messages.has(turn.id) || turn.id === state.streamState.assistantMessageId) {
          messages.set(turn.id, turn);
        }
      }
      local.conversations[id] = {
        ...conversation,
        messages: [...messages.values()].sort((a, b) => a.timestamp - b.timestamp),
      };
    }
    local.activeId = state.activeId && local.conversations[state.activeId] ? state.activeId : null;
    saveConversations(local);
    set({
      assistantName,
      conversations: Object.values(local.conversations).sort((a, b) => b.updatedAt - a.updatedAt),
      activeId: local.activeId,
      messages: local.activeId ? local.conversations[local.activeId].messages : [],
    });
  });

  return {
    assistantName: 'Igris',
    setAssistantName: assistantName => set({ assistantName }),
    syncConversations: sync.refresh,
    shareImportedConversations: () => {
      for (const conversation of get().conversations) {
        sync.importHistory(conversation);
      }
    },
    clearConversations: async () => {
      if (get().streamState.isStreaming) throw new Error('Wait for the current reply to finish.');
      await sync.clear();
      localStorage.removeItem(CONVERSATIONS_KEY);
      set({ conversations: [], activeId: null, messages: [], queuedMessages: [] });
    },
    conversations: convList,
    activeId: initial.activeId,
    messages:
      initial.activeId && initial.conversations[initial.activeId]
        ? initial.conversations[initial.activeId].messages
        : [],
    streamState: INITIAL_STREAM,
    queuedMessages: [],

    models: [],
    modelsLoading: true,
    selectedModel: '',
    serverInfo: null,
    savings: null,

    settings: loadSettings(),

    commandPaletteOpen: false,
    sidebarOpen: typeof window !== 'undefined' ? window.innerWidth >= 1024 : true,
    systemPanelOpen: typeof window !== 'undefined' ? window.innerWidth >= 1200 : true,

    optInEnabled: localStorage.getItem(OPTIN_KEY) === 'true',
    optInDisplayName: localStorage.getItem(OPTIN_NAME_KEY) || '',
    optInEmail: localStorage.getItem(OPTIN_EMAIL_KEY) || '',
    optInAnonId: localStorage.getItem(OPTIN_ANONID_KEY) || crypto.randomUUID(),
    optInModalOpen: false,

    // �� Conversations �����������������������������������������������

    loadConversations: () => {
      const store = loadConversations();
      set({
        conversations: Object.values(store.conversations).sort(
          (a, b) => b.updatedAt - a.updatedAt,
        ),
        activeId: store.activeId,
        messages: store.activeId ? store.conversations[store.activeId]?.messages ?? [] : [],
      });
    },

    importOverlayConversation: async () => {
      try {
        const { invoke } = await import('@tauri-apps/api/core');
        const raw = await invoke<string>('get_overlay_conversation');
        if (!raw || raw === '[]') return;
        const overlay = JSON.parse(raw);
        if (!overlay.id || !overlay.messages?.length) return;
        const store = currentConversations();
        const existing = store.conversations[overlay.id];
        // Only update if the overlay has newer/more messages
        if (existing && existing.messages.length >= overlay.messages.length) return;
        store.conversations[overlay.id] = {
          id: overlay.id,
          title: overlay.title || 'Overlay chat',
          createdAt: overlay.createdAt || Date.now(),
          updatedAt: overlay.updatedAt || Date.now(),
          model: overlay.model || 'default',
          messages: overlay.messages,
        };
        saveConversations(store);
        sync.importHistory(store.conversations[overlay.id]);
        set({
          conversations: Object.values(store.conversations).sort(
            (a, b) => b.updatedAt - a.updatedAt,
          ),
        });
      } catch {
        // Overlay command unavailable (non-Tauri or no overlay data)
      }
    },

    createConversation: (model?: string) => {
      const store = currentConversations();
      const conv: Conversation = {
        id: generateId(),
        title: 'New chat',
        createdAt: Date.now(),
        updatedAt: Date.now(),
        model: model || get().selectedModel || 'default',
        messages: [],
      };
      store.conversations[conv.id] = conv;
      store.activeId = conv.id;
      saveConversations(store);
      set({
        conversations: Object.values(store.conversations).sort(
          (a, b) => b.updatedAt - a.updatedAt,
        ),
        activeId: conv.id,
        messages: [],
      });
      return conv.id;
    },

    selectConversation: (id: string) => {
      const store = currentConversations();
      store.activeId = id;
      saveConversations(store);
      const conv = get().conversations.find(item => item.id === id) ?? store.conversations[id];
      set({
        activeId: id,
        messages: conv ? conv.messages : [],
      });
    },

    deleteConversation: (id: string) => {
      const streamState = get().streamState;
      if (streamState.isStreaming && streamState.conversationId === id) return;

      const store = currentConversations();
      delete store.conversations[id];
      sync.remove(id);
      if (store.activeId === id) {
        const remaining = Object.keys(store.conversations);
        store.activeId = remaining.length > 0 ? remaining[0] : null;
      }
      saveConversations(store);
      const convList = Object.values(store.conversations).sort(
        (a, b) => b.updatedAt - a.updatedAt,
      );
      const activeConv = store.activeId
        ? store.conversations[store.activeId]
        : null;
      set((s) => ({
        conversations: convList,
        activeId: store.activeId,
        messages: activeConv ? activeConv.messages : [],
        queuedMessages: s.queuedMessages.filter((m) => m.conversationId !== id),
      }));
    },

    loadMessages: (conversationId: string | null) => {
      if (!conversationId) {
        set({ messages: [] });
        return;
      }
      const store = currentConversations();
      const conv = store.conversations[conversationId];
      set({ messages: conv ? conv.messages : [] });
    },

    addMessage: (conversationId: string, message: ChatMessage) => {
      const store = currentConversations();
      const conv = store.conversations[conversationId];
      if (!conv) return;
      conv.messages.push(message);
      conv.updatedAt = Date.now();
      if (message.role === 'user' && conv.title === 'New chat') {
        conv.title =
          message.content.slice(0, 50) +
          (message.content.length > 50 ? '...' : '');
      }
      saveConversations(store);
      if (message.role === 'user' || message.content) sync.save(conv, [message]);
      const conversations = Object.values(store.conversations).sort(
        (a, b) => b.updatedAt - a.updatedAt,
      );
      if (get().activeId === conversationId) {
        set({ messages: [...conv.messages], conversations });
      } else {
        set({ conversations });
      }
    },

    updateLastAssistant: (
      conversationId: string,
      content: string,
      toolCalls?: ToolCallInfo[],
      usage?: TokenUsage,
      telemetry?: MessageTelemetry,
      audio?: { url: string },
      researchTraces?: ResearchSearchTrace[],
      researchSources?: ResearchSource[],
    ) => {
      const state = get();
      const conv = state.conversations.find(item => item.id === conversationId);
      if (!conv) return;
      const streamId = state.streamState.conversationId === conversationId
        ? state.streamState.assistantMessageId : undefined;
      const index = streamId
        ? conv.messages.findIndex(turn => turn.id === streamId)
        : conv.messages.length - 1;
      const message = conv.messages[index];
      if (message?.role !== 'assistant') return;
      const updated = { ...message, content };
      if (toolCalls) updated.toolCalls = toolCalls;
      if (usage) updated.usage = usage;
      if (telemetry) updated.telemetry = telemetry;
      if (audio) updated.audio = audio;
      if (researchTraces) updated.researchTraces = researchTraces;
      if (researchSources) updated.researchSources = researchSources;
      const messages = [...conv.messages];
      messages[index] = updated;
      const next = { ...conv, messages, updatedAt: Date.now() };
      if (next.updatedAt - lastDraftWrite >= 500 || !state.streamState.isStreaming) {
        const local = currentConversations();
        if (local.conversations[conversationId]) {
          local.conversations[conversationId] = next;
          saveConversations(local);
        }
        lastDraftWrite = next.updatedAt;
      }
      if (!state.streamState.isStreaming) sync.save(next, [updated]);
      set({
        conversations: state.conversations.map(item => item.id === conversationId ? next : item),
        ...(state.activeId === conversationId ? { messages } : {}),
      });
    },

    setStreamState: (partial: Partial<StreamState>) => {
      set((s) => ({ streamState: { ...s.streamState, ...partial } }));
    },

    resetStream: () => {
      const state = get();
      const conversation = state.conversations.find(item => item.id === state.streamState.conversationId);
      const message = state.streamState.assistantMessageId
        ? conversation?.messages.find(turn => turn.id === state.streamState.assistantMessageId)
        : conversation?.messages[conversation.messages.length - 1];
      if (conversation && message?.role === 'assistant' && message.content) {
        const local = currentConversations();
        if (local.conversations[conversation.id]) {
          local.conversations[conversation.id] = conversation;
          saveConversations(local);
          sync.save(conversation, [message]);
        }
      }
      set({ streamState: INITIAL_STREAM });
    },

    enqueueMessage: (item: QueuedChatMessage) => {
      set((s) => ({ queuedMessages: [...s.queuedMessages, item] }));
    },

    removeQueuedMessage: (id: string) => {
      set((s) => ({
        queuedMessages: s.queuedMessages.filter((item) => item.id !== id),
      }));
    },

    shiftQueuedMessage: (conversationId?: string | null) => {
      const queue = get().queuedMessages;
      if (queue.length === 0) return undefined;
      let idx =
        conversationId !== undefined
          ? queue.findIndex((item) => item.conversationId === conversationId)
          : 0;
      if (idx === -1) idx = 0;
      const [next] = queue.slice(idx, idx + 1);
      set({
        queuedMessages: [...queue.slice(0, idx), ...queue.slice(idx + 1)],
      });
      return next;
    },

    // �� Deep Research ���������������������������������������������
    deepResearch: false,
    setDeepResearch: (on: boolean) => set({ deepResearch: on }),

    // �� Models & server ��������������������������������������������

    setModels: (models: ModelInfo[]) =>
      set((state) => {
        // Ollama returns embed-only models (e.g. nomic-embed-text) in the
        // same list as chat models. Auto-picking models[0] selected the
        // embedder and every chat failed with HTTP 400 "does not support
        // chat". Prefer a real chat model for selection / fallback.
        const chatModels = models.filter((m) => !isEmbedOnlyModel(m.id));
        const migratedDefault =
          state.settings.defaultModel === 'qwen3.5:4b-q4_K_M' ||
          (state.settings.defaultModel === 'qwen3.5:9b' &&
            !chatModels.some((m) => m.id === 'qwen3.5:9b'))
            ? (chatModels.find((m) => m.id === 'qwen3.5:4b')?.id ?? '')
            : state.settings.defaultModel;
        const preferred =
          (migratedDefault &&
            chatModels.some((m) => m.id === migratedDefault) &&
            migratedDefault) ||
          chatModels[0]?.id ||
          models.find((m) => !isEmbedOnlyModel(m.id))?.id ||
          '';

        const currentIsBad =
          !!state.selectedModel && isEmbedOnlyModel(state.selectedModel);
        const currentMissing =
          !!state.selectedModel &&
          !models.some((m) => m.id === state.selectedModel);
        const nextSettings =
          migratedDefault !== state.settings.defaultModel
            ? { ...state.settings, defaultModel: migratedDefault }
            : state.settings;
        if (nextSettings !== state.settings) {
          saveSettings(nextSettings);
        }

        if (!state.selectedModel || currentIsBad || currentMissing) {
          // Prefer a real chat model. If none exist, clear a bad/missing
          // selection rather than keeping an embed-only id that 400s on chat.
          return {
            models,
            selectedModel: preferred,
            settings: nextSettings,
          };
        }
        return { models, settings: nextSettings };
      }),
    setModelsLoading: (loading: boolean) => set({ modelsLoading: loading }),
    setSelectedModel: (model: string) => set({ selectedModel: model }),
    setServerInfo: (info: ServerInfo | null) => set({ serverInfo: info }),
    setSavings: (data: SavingsData | null) => set({ savings: data }),
    incrementSavings: (usage: TokenUsage) => {
      const cur = get().savings;
      const prompt = usage.prompt_tokens ?? 0;
      const completion = usage.completion_tokens ?? 0;
      const total = usage.total_tokens ?? prompt + completion;
      set({
        savings: {
          total_calls: (cur?.total_calls ?? 0) + 1,
          total_prompt_tokens: (cur?.total_prompt_tokens ?? 0) + prompt,
          total_completion_tokens: (cur?.total_completion_tokens ?? 0) + completion,
          total_tokens: (cur?.total_tokens ?? 0) + total,
          local_cost: cur?.local_cost ?? 0,
          per_provider: cur?.per_provider ?? [],
          token_counting_version: cur?.token_counting_version,
        },
      });
    },

    liveEnergy: null,
    setLiveEnergy: (data: LiveEnergyMetrics | null) => set({ liveEnergy: data }),

    cachedConnectors: null,
    setCachedConnectors: (list) => set({ cachedConnectors: list }),

    // �� Settings ���������������������������������������������������

    updateSettings: (partial: Partial<Settings>) => {
      const updated = { ...get().settings, ...partial, theme: 'dark' as const };
      saveSettings(updated);
      set({ settings: updated });
    },

    // �� UI ����������������������������������������������������������

    setCommandPaletteOpen: (open: boolean) => set({ commandPaletteOpen: open }),
    toggleSidebar: () => set((s) => ({ sidebarOpen: !s.sidebarOpen })),
    setSidebarOpen: (open: boolean) => set({ sidebarOpen: open }),
    toggleSystemPanel: () => set((s) => ({ systemPanelOpen: !s.systemPanelOpen })),
    setSystemPanelOpen: (open: boolean) => set({ systemPanelOpen: open }),

    // �� Agents �����������������������������������������������������

    managedAgents: [],
    managedAgentsLoading: false,
    selectedAgentId: null,

    setManagedAgents: (agents) => set({ managedAgents: agents }),
    setManagedAgentsLoading: (loading) => set({ managedAgentsLoading: loading }),
    setSelectedAgentId: (id) => set({ selectedAgentId: id }),

    agentEvents: [],
    addAgentEvent: (event) => set((s) => ({
      agentEvents: [...s.agentEvents.slice(-99), event],
    })),
    clearAgentEvents: () => set({ agentEvents: [] }),

    // �� Logs ��������������������������������������������������������
    ...(() => {
      const { logEntries, logRetention } = loadDesktopLogs();
      return saveDesktopLogs(logEntries, logRetention);
    })(),
    setLogRetention: (retention) => set((s) => saveDesktopLogs(recentLogs(s.logEntries, retention), retention)),
    pruneLogs: () => set((s) => {
      const live = recentLogs(s.logEntries, s.logRetention);
      return live.length === s.logEntries.length ? s : saveDesktopLogs(live, s.logRetention);
    }),
    addLogEntry: (entry) => set((s) => saveDesktopLogs(recentLogs([...s.logEntries, entry], s.logRetention), s.logRetention)),
    clearLogs: () => set((s) => saveDesktopLogs([], s.logRetention)),

    // �� Model loading �����������������������������������������������
    modelLoading: false,
    setModelLoading: (loading) => set({ modelLoading: loading }),

    // �� Opt-in sharing ����������������������������������������������

    setOptIn: (enabled: boolean, displayName: string, email: string) => {
      const anonId = get().optInAnonId;
      localStorage.setItem(OPTIN_KEY, String(enabled));
      localStorage.setItem(OPTIN_NAME_KEY, displayName);
      localStorage.setItem(OPTIN_EMAIL_KEY, email);
      localStorage.setItem(OPTIN_ANONID_KEY, anonId);
      set({ optInEnabled: enabled, optInDisplayName: displayName, optInEmail: email });
    },
    setOptInModalOpen: (open: boolean) => set({ optInModalOpen: open }),
  };
});

export { generateId };
