import { el } from './dom.js';
import { redactInlineSecret } from '../lib/security.js';

// 只把强调、行内代码和受控作品路径渲染为元素，其他内容始终按文本显示。
export function assistantMessageContent(value, { format = false } = {}) {
  const node = el('div', { class: 'assistant-chat-content' });
  const text = redactInlineSecret(value || '').slice(0, 8000);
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
      node.append(unsafe ? document.createTextNode(path)
        : el('a', { href: path, target: '_blank', rel: 'noopener noreferrer' }, path));
    }
    start = match.index + raw.length;
  }
  node.append(document.createTextNode(text.slice(start)));
  return node;
}
