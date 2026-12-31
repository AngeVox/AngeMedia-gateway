import { modelSelectionSnapshot } from './assistant-model-selection.js';
const PREFIX = 'studio_assistant_private_v1:';
const uuid = /^[a-f0-9]{32}$/;
const tabs = new WeakMap();
const draftKey = (sessionId) => !sessionId ? 'new' : (uuid.test(sessionId) ? sessionId : null);
const validText = (text) => typeof text === 'string' && text.length > 0 && text.length <= 8000;

// One tab and principal share the same record across mount/unmount. Storage may be disabled.
export function assistantStorage(storage, owner) {
  if (!tabs.has(storage)) tabs.set(storage, new Map());
  const tab = tabs.get(storage);
  if (tab.has(owner)) return tab.get(owner);
  const key = PREFIX + encodeURIComponent(owner), listeners = new Set();
  let fallback;
  function read() {
    try {
      const value = fallback ?? JSON.parse(storage.getItem(key));
      if (!value || value.owner !== owner) return {};
      const sessionId = uuid.test(value.sessionId || '') ? value.sessionId : null;
      const pending = value.pending;
      if (pending && (!uuid.test(pending.key) || !uuid.test(pending.sessionId)
          || !validText(pending.message) || !pending.message.trim()
          || (pending.modelSelection !== undefined && (!modelSelectionSnapshot(pending.modelSelection)
            || pending.webSearchQuery !== undefined || (pending.modelSelectionLabel !== undefined
              && (typeof pending.modelSelectionLabel !== 'string' || pending.modelSelectionLabel.length > 800))))
          || (pending.webSearchQuery !== undefined && (typeof pending.webSearchQuery !== 'string'
            || !pending.webSearchQuery.trim() || pending.webSearchQuery.length > 300)))) return { sessionId };
      const drafts = Object.fromEntries(Object.entries(value.drafts || {}).filter(([id, text]) =>
        (id === 'new' || uuid.test(id)) && validText(text)));
      return { sessionId, pending, ...(Object.keys(drafts).length ? { drafts } : {}) };
    } catch (_) { return {}; }
  }
  function write(change) {
    const value = { ...read(), ...change, owner };
    try { storage.setItem(key, JSON.stringify(value)); fallback = undefined; }
    catch (_) { fallback = value; }
  }
  function withDraft(id, text) {
    const drafts = { ...read().drafts };
    if (id && validText(text)) drafts[id] = text;
    else if (id) delete drafts[id];
    return drafts;
  }
  const store = {
    read, write,
    draft: (sessionId) => read().drafts?.[draftKey(sessionId)] || '',
    editDraft(sessionId, text) { write({ drafts: withDraft(draftKey(sessionId), text) }); },
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    // Only settle the intent still owned by this account/conversation. Never recreate a
    // logged-out or superseded record; UI notifications don't grant permission to send.
    settle(intent, sessionId, outcome, origin) {
      const pending = read().pending;
      if (!pending || pending.key !== intent.key || pending.sessionId !== intent.sessionId) return false;
      write({ sessionId, pending: null, drafts: withDraft(draftKey(sessionId), outcome.draft) });
      for (const listener of listeners) listener(intent, sessionId, outcome, origin);
      return true;
    },
    clear() { try { storage.removeItem(key); fallback = undefined; } catch (_) { fallback = {}; } },
  };
  tab.set(owner, store);
  return store;
}

export function clearAssistantStorage() {
  let storage; try { storage = globalThis.sessionStorage; } catch (_) { return; }
  if (!storage) return;
  // Also clear accounts which haven't opened the panel since the last page reload.
  for (const store of tabs.get(storage)?.values() || []) store.clear();
  tabs.delete(storage);
  try {
    for (let i = storage.length - 1; i >= 0; i--) {
      const key = storage.key(i);
      if (key?.startsWith(PREFIX)) storage.removeItem(key);
    }
  } catch (_) { /* unavailable */ }
}
