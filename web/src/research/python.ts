/* A small Python highlighter for the read-only strategy view. It only colours text: every character
   of the line is kept, so the view always shows the code exactly as saved. */

export type TokenKind = "plain" | "keyword" | "string" | "comment" | "number" | "name";

export interface Token {
  text: string;
  kind: TokenKind;
}

const KEYWORDS = new Set([
  "False", "None", "True", "and", "as", "assert", "async", "await", "break", "class", "continue",
  "def", "del", "elif", "else", "except", "finally", "for", "from", "global", "if", "import", "in",
  "is", "lambda", "nonlocal", "not", "or", "pass", "raise", "return", "try", "while", "with", "yield",
]);

const STRING = String.raw`"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'`;
const TOKEN = new RegExp(
  [String.raw`(#.*$)`, `(${STRING})`, String.raw`(\b\d+(?:\.\d+)?\b)`, String.raw`([A-Za-z_]\w*)`, String.raw`(\s+|.)`].join("|"),
  "g",
);

export function tokenizePython(line: string): Token[] {
  const tokens: Token[] = [];
  for (const match of line.matchAll(TOKEN)) {
    const text = match[0];
    let kind: TokenKind = "plain";
    if (match[1] !== undefined) kind = "comment";
    else if (match[2] !== undefined) kind = "string";
    else if (match[3] !== undefined) kind = "number";
    else if (match[4] !== undefined) kind = KEYWORDS.has(text) ? "keyword" : "name";
    tokens.push({ text, kind });
  }
  return tokens;
}
