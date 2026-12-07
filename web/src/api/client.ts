import type { paths } from "./schema";

type Paths = paths;

export type GetPath = {
  [P in keyof Paths]: Paths[P] extends { get: unknown } ? P : never;
}[keyof Paths];

export type GetResponse<P extends GetPath> = Paths[P] extends {
  get: { responses: { 200: { content: { "application/json": infer R } } } };
}
  ? R
  : never;

export interface ErrorBody {
  code: string;
  message: string;
  hint: string | null;
  details: Record<string, string>;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly hint: string | null;
  readonly details: Record<string, string>;

  constructor(status: number, body: ErrorBody) {
    super(body.message);
    this.name = "ApiError";
    this.status = status;
    this.code = body.code;
    this.hint = body.hint;
    this.details = body.details;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function errorBodyOf(payload: unknown, status: number): ErrorBody {
  const fallback: ErrorBody = {
    code: status === 404 ? "not_found" : "http_error",
    message: `HTTP ${status}`,
    hint: null,
    details: {},
  };
  if (!isRecord(payload) || !isRecord(payload.error)) {
    return fallback;
  }
  const error = payload.error;
  const code = typeof error.code === "string" ? error.code : fallback.code;
  const message = typeof error.message === "string" ? error.message : fallback.message;
  const hint = typeof error.hint === "string" ? error.hint : null;
  const details = isRecord(error.details) ? (error.details as Record<string, string>) : {};
  return { code, message, hint, details };
}

async function request<T>(path: string): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      method: "GET",
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    });
  } catch {
    throw new ApiError(0, {
      code: "network",
      message: "The server cannot be reached.",
      hint: null,
      details: {},
    });
  }
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    throw new ApiError(response.status, errorBodyOf(payload, response.status));
  }
  return (await response.json()) as T;
}

export function apiGet<P extends GetPath>(path: P): Promise<GetResponse<P>> {
  return request<GetResponse<P>>(path);
}

async function send<T>(method: "POST" | "PUT" | "DELETE", path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers: body === undefined ? { Accept: "application/json" } : { "Content-Type": "application/json", Accept: "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
    });
  } catch {
    throw new ApiError(0, { code: "network", message: "The server cannot be reached.", hint: null, details: {} });
  }
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    throw new ApiError(response.status, errorBodyOf(payload, response.status));
  }
  return (await response.json()) as T;
}

/* For URLs with parameters (query strings, symbols); the caller names the response type. */
export function getJson<T>(path: string): Promise<T> {
  return request<T>(path);
}

export function postJson<T>(path: string, body: unknown): Promise<T> {
  return send<T>("POST", path, body);
}

export function putJson<T>(path: string, body: unknown): Promise<T> {
  return send<T>("PUT", path, body);
}

export function deleteJson<T>(path: string): Promise<T> {
  return send<T>("DELETE", path);
}
