import { useState, type ReactNode } from "react";

import { compare } from "../money/decimal";

export type SortKind = "text" | "decimal";

export interface Column<R> {
  key: string;
  label: string;
  sort?: SortKind;
  value?: (row: R) => string;
  render: (row: R) => ReactNode;
  align?: "start" | "end";
}

type Direction = "ascending" | "descending";

function order<R>(rows: readonly R[], column: Column<R>, direction: Direction): R[] {
  const sign = direction === "ascending" ? 1 : -1;
  const valueOf = column.value ?? (() => "");
  const sorted = [...rows];
  sorted.sort((a, b) => {
    const x = valueOf(a);
    const y = valueOf(b);
    if (column.sort === "decimal") {
      return sign * compare(x, y);
    }
    return sign * x.localeCompare(y);
  });
  return sorted;
}

/* A table whose headers sort the rows. Decimal columns compare as decimal strings, never floats. */
export function DataTable<R>({
  caption,
  columns,
  rows,
  rowKey,
  empty,
}: {
  caption: string;
  columns: readonly Column<R>[];
  rows: readonly R[];
  rowKey: (row: R) => string;
  empty: string;
}) {
  const [sort, setSort] = useState<{ key: string; direction: Direction } | null>(null);
  const active = columns.find((column) => column.key === sort?.key);
  const shown =
    active && sort ? order(rows, active, sort.direction) : rows;

  function toggle(column: Column<R>) {
    setSort((current) => {
      if (current?.key === column.key) {
        return { key: column.key, direction: current.direction === "ascending" ? "descending" : "ascending" };
      }
      return { key: column.key, direction: column.sort === "decimal" ? "descending" : "ascending" };
    });
  }

  return (
    <div className="table-wrap">
      <table>
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map((column) => {
              const direction = sort?.key === column.key ? sort.direction : undefined;
              return (
                <th
                  key={column.key}
                  scope="col"
                  aria-sort={column.sort && direction ? direction : column.sort ? "none" : undefined}
                  className={column.align === "end" ? "num" : undefined}
                >
                  {column.sort ? (
                    <button type="button" className="sort" onClick={() => toggle(column)}>
                      {column.label}
                      <span className={`sort-mark ${direction ?? ""}`} aria-hidden="true" />
                    </button>
                  ) : (
                    column.label
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {shown.length === 0 ? (
            <tr>
              <td colSpan={columns.length} className="empty">
                {empty}
              </td>
            </tr>
          ) : (
            shown.map((row) => (
              <tr key={rowKey(row)}>
                {columns.map((column) => (
                  <td key={column.key} className={column.align === "end" ? "num" : undefined}>
                    {column.render(row)}
                  </td>
                ))}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
