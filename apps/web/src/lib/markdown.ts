/**
 * Tiny Markdown subset for drafted summaries: headings, paragraphs, bullet / numbered lists (one level
 * of nesting), fenced code, **bold** and `code`. Produces a token tree rendered as React elements, so
 * no HTML from the summary (which may come from an LLM) is ever injected into the page.
 */
export type Inline = { type: 'text' | 'bold' | 'code'; text: string };
export type Block =
  | { type: 'heading'; level: number; inline: Inline[] }
  | { type: 'paragraph'; inline: Inline[] }
  | { type: 'list'; ordered: boolean; items: { inline: Inline[]; children: Inline[][] }[] }
  | { type: 'code'; text: string };

export function parseInline(text: string): Inline[] {
  const out: Inline[] = [];
  const re = /(\*\*([^*]+)\*\*|`([^`]+)`)/g;
  let last = 0;
  for (const m of text.matchAll(re)) {
    const i = m.index ?? 0;
    if (i > last) out.push({ type: 'text', text: text.slice(last, i) });
    out.push(m[2] !== undefined ? { type: 'bold', text: m[2] } : { type: 'code', text: m[3] ?? '' });
    last = i + m[0].length;
  }
  if (last < text.length) out.push({ type: 'text', text: text.slice(last) });
  return out;
}

export function parseMarkdown(src: string): Block[] {
  const lines = src.replace(/\r\n/g, '\n').split('\n');
  const blocks: Block[] = [];
  let para: string[] = [];
  const flush = () => {
    if (para.length) blocks.push({ type: 'paragraph', inline: parseInline(para.join(' ')) });
    para = [];
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i] ?? '';
    if (line.startsWith('```')) {
      flush();
      const code: string[] = [];
      i++;
      while (i < lines.length && !(lines[i] ?? '').startsWith('```')) code.push(lines[i++] ?? '');
      blocks.push({ type: 'code', text: code.join('\n') });
      continue;
    }
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      flush();
      blocks.push({ type: 'heading', level: heading[1]!.length, inline: parseInline(heading[2] ?? '') });
      continue;
    }
    const item = /^(\s*)(?:[-*]|(\d+)\.)\s+(.*)$/.exec(line);
    if (item) {
      flush();
      const nested = (item[1] ?? '').length >= 2;
      const ordered = item[2] !== undefined;
      const prev = blocks.at(-1);
      if (nested && prev?.type === 'list' && prev.items.length) {
        prev.items.at(-1)!.children.push(parseInline(item[3] ?? ''));
      } else if (prev?.type === 'list' && prev.ordered === ordered) {
        prev.items.push({ inline: parseInline(item[3] ?? ''), children: [] });
      } else {
        blocks.push({ type: 'list', ordered, items: [{ inline: parseInline(item[3] ?? ''), children: [] }] });
      }
      continue;
    }
    if (!line.trim()) {
      flush();
      continue;
    }
    para.push(line.trim());
  }
  flush();
  return blocks;
}
