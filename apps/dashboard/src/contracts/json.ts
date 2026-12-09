/** Parse JSON while rejecting duplicate object keys at every nesting level. */
export function parseJsonStrict(source: string): unknown {
  const containers: ({ kind: 'object'; keys: Set<string> } | { kind: 'array' })[] = [];
  let index = 0;

  while (index < source.length) {
    const char = source[index];
    if (char === '"') {
      const start = index++;
      let closed = false;
      while (index < source.length) {
        if (source[index] === '\\') {
          index += 2;
        } else if (source[index] === '"') {
          index += 1;
          closed = true;
          break;
        } else {
          index += 1;
        }
      }
      if (closed) {
        let next = index;
        while (next < source.length && /\s/.test(source[next])) next += 1;
        const current = containers[containers.length - 1];
        if (source[next] === ':' && current?.kind === 'object') {
          let key: string;
          try {
            key = JSON.parse(source.slice(start, index)) as string;
          } catch {
            // Let JSON.parse below report malformed JSON with its native syntax error.
            index += 1;
            continue;
          }
          if (current.keys.has(key)) throw new Error(`Duplicate JSON object key: ${JSON.stringify(key)}.`);
          current.keys.add(key);
        }
      }
      continue;
    }

    if (char === '{') containers.push({ kind: 'object', keys: new Set<string>() });
    else if (char === '[') containers.push({ kind: 'array' });
    else if (char === '}' || char === ']') containers.pop();
    index += 1;
  }

  return JSON.parse(source) as unknown;
}
