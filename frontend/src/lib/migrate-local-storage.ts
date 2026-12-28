// Run before the app's stores are imported so their first read finds saved settings.
try {
  const keys = Array.from({ length: localStorage.length }, (_, index) => localStorage.key(index));
  for (const key of keys) {
    if (!key?.startsWith('openjarvis-')) continue;
    const replacement = 'igris-' + key.slice('openjarvis-'.length);
    const previous = localStorage.getItem(key);
    if (previous === null) continue;
    if (localStorage.getItem(replacement) === null) {
      localStorage.setItem(replacement, previous);
    }
    localStorage.removeItem(key);
  }
} catch {
  // Access can be disabled or the storage quota full. Leave keys that could not migrate.
}
