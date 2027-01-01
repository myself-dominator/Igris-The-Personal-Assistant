interface MemoryContextPreferences {
  enabled: boolean;
  top_k?: number;
  min_score?: number;
  max_tokens?: number;
}

export function getMemoryContextPreferences(): MemoryContextPreferences {
  try {
    const read = (key: string, min: number, max: number, integer: boolean) => {
      const raw = localStorage.getItem(`igris-memory-${key}`);
      const value = raw === null ? NaN : Number(raw);
      return value >= min && value <= max && (!integer || Number.isInteger(value)) ? value : undefined;
    };
    return {
      enabled: localStorage.getItem('igris-memory-enabled') !== 'false',
      top_k: read('top-k', 1, 20, true),
      min_score: read('min-score', 0, 1, false),
      max_tokens: read('max-tokens', 256, 8192, true),
    };
  } catch {
    return { enabled: true };
  }
}
