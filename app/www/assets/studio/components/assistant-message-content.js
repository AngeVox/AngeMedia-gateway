import { t } from '../i18n.js';
import { el } from './dom.js';
import { redactInlineSecret } from '../lib/security.js';

// 只把强调、行内代码和受控作品路径渲染为元素，其他内容始终按文本显示。
export function assistantMessageContent(value, { format = false, linkPaths = true } = {}) {
  const node = el('div', { class: 'assistant-chat-content' });
  const text = redactInlineSecret(value || '').slice(0, 8000);
  // A complete JSON answer is data, not Markdown. Preserve the sanitized text exactly.
  if (format && ['{', '[', '"'].includes(text.trimStart()[0])) {
    try {
      JSON.parse(text);
      node.textContent = text;
      return node;
    } catch { /* Not a complete JSON value; render ordinary prose below. */ }
  }
  const tokens = /\*\*([^*\n]+)\*\*|`([^`\n]+)`|(\/(?:generated|uploads)\/[A-Za-z0-9_./%-]+)/g;
  let start = 0;
  for (const match of text.matchAll(tokens)) {
    node.append(document.createTextNode(text.slice(start, match.index)));
    const [raw, strong, code, path] = match;
    if (strong || code) {
      node.append(format ? el(strong ? 'strong' : 'code', {}, strong || code) : document.createTextNode(raw));
    } else {
      const unsafe = /[A-Za-z0-9:/]/.test(text[match.index - 1] || '')
        || /[?#]/.test(text[match.index + path.length] || '')
        || /(?:^|\/)\.{1,2}(?:\/|$)|%2e|%2f|%5c/i.test(path);
      node.append(unsafe || !linkPaths ? document.createTextNode(path)
        : el('a', { href: path, target: '_blank', rel: 'noopener noreferrer' }, path));
    }
    start = match.index + raw.length;
  }
  node.append(document.createTextNode(text.slice(start)));
  return node;
}

// Lifetime: one open dialog. Store only scoped IDs and disclosure state, never reply text.
export function rejectedReplyDisclosures() {
  const folded = new Set(), rendered = new Map();
  return {
    beforeRender(reset) {
      let focused;
      for (const [key, node] of rendered) {
        if (node.open) folded.delete(key); else folded.add(key);
        if (document.activeElement === node.firstElementChild) focused = key;
      }
      rendered.clear();
      if (reset) folded.clear();
      return focused;
    },
    render(identity, value) {
      if (typeof value !== 'string' || !value.trim()) return null;
      const key = JSON.stringify(identity);
      const node = el('details', { class: 'assistant-original-reply', open: !folded.has(key) },
        el('summary', {}, t('assistantChat.originalReply')),
        assistantMessageContent(value, { format: true, linkPaths: false }));
      rendered.set(key, node);
      return node;
    },
    restoreFocus(key) {
      rendered.get(key)?.firstElementChild.focus({ preventScroll: true });
    },
  };
}
