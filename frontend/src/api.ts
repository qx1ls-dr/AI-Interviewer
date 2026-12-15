export type Config = { provider: string; auth_required: boolean; version: string };
export type User = { id: number; username: string; role: "admin" | "organizer"; active: boolean };

export type SurveyState = "draft" | "published" | "closed" | "analyzing" | "ready" | "archived" | "error";
export type SurveyForm = {
  title: string;
  goal: string;
  course: string;
  questions: string[];
  threshold: number;
  max_clarifications: number;
  deadline: string | null;
  codebook: string[];
};
export type Survey = SurveyForm & { id: number; state: SurveyState; invited?: number; completed?: number };
export type Invitation = { id: number; token: string };
export type Preview = { id: number; title: string; goal: string; count: number; session_id: number | null };
export type ChatMessage = { role: "assistant" | "user"; content: string };
export type Session = {
  session_id: number;
  messages: ChatMessage[];
  summary: string | null;
  version: number;
  pending: string | null;
  status: "active" | "review" | "confirmed" | "crisis";
  question_index: number;
  count: number;
  can_delete: boolean;
  crisis_contacts: string | null;
};
export type Turn = { client_message_id: string; version: number; content: string };
export type Sentiment = { positive: number; neutral: number; negative: number; mixed: number };
export type Topic = {
  name: string;
  respondent_count: number;
  share: number;
  sentiment: Sentiment;
  strengths: string[];
  problems: string[];
  suggestions: string[];
  quotes: string[];
};
export type Analysis = {
  state: SurveyState;
  survey_id: number;
  title: string;
  completed_interviews: number;
  threshold: number;
  analyzed_at: string | null;
  codebook_version: number;
  llm_used: boolean;
  topics: Topic[];
};

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function checked(path: string, init?: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch("/api" + path, { ...init, credentials: "same-origin", cache: "no-store" });
  } catch {
    throw new Error("Нет связи с сервером. Проверьте подключение и повторите.");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      typeof body?.detail === "string" ? body.detail : "Сервер не смог выполнить запрос. Повторите попытку.",
      response.status,
    );
  }
  return response;
}

export async function api<T>(path: string, method = "GET", data?: unknown, interviewKey?: string): Promise<T> {
  const headers = new Headers();
  if (data !== undefined) headers.set("Content-Type", "application/json");
  if (interviewKey) headers.set("X-Interview-Key", interviewKey);
  const response = await checked(path, {
    method,
    headers,
    body: data === undefined ? undefined : JSON.stringify(data),
  });
  if (response.status === 204) return undefined as T;
  try {
    return await response.json() as T;
  } catch {
    throw new Error("Сервер вернул неполный ответ. Повторите попытку.");
  }
}

export const errorText = (error: unknown) =>
  error instanceof Error ? error.message : "Операция не выполнена. Повторите попытку.";

export async function download(path: string, filename: string) {
  const response = await checked(path);
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
