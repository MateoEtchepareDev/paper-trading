/* The strategy code, read-only: monospaced, numbered lines and simple Python colours. */
import { tokenizePython } from "../research/python";

export function CodeView({ code, label }: { code: string; label: string }) {
  const lines = code.split("\n");
  return (
    <div className="code-view" role="region" aria-label={label} tabIndex={0}>
      <pre>
        <code>
          {lines.map((line, index) => (
            <span className="code-line" key={index}>
              <span className="code-number" aria-hidden="true">
                {index + 1}
              </span>
              {tokenizePython(line).map((token, part) =>
                token.kind === "plain" ? (
                  <span key={part}>{token.text}</span>
                ) : (
                  <span key={part} className={`tok-${token.kind}`}>
                    {token.text}
                  </span>
                ),
              )}
              {"\n"}
            </span>
          ))}
        </code>
      </pre>
    </div>
  );
}
