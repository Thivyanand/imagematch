export type CompareResult = { score: number; classification: string; metrics: Record<string, number>; difference_image: string };
export type EventRecord = { id: string; name: string; description: string; status: "draft" | "active" | "paused" | "completed"; starts_at: string | null; ends_at: string | null; max_attempts: number; reference_visibility: "hidden" | "revealed"; created_at: string; created_by?: string };
export type Challenge = { id: string; event_id: string; title: string; reference_revealed?: boolean; is_active?: boolean; scoring_version?: string; created_at?: string };
export type Participant = { display_name: string; participant_code: string; message: string };
export type Submission = { id?: string; submission_id?: string; similarity_score?: number; score?: number; classification: string; status: string; submitted_at?: string; display_name?: string; phash_score?: number; ssim_score?: number; orb_score?: number };
export type LeaderboardEntry = { rank: number; display_name: string; similarity_score: number; classification: string; submitted_at: string };
export type Page<T> = { items: T[]; page: number; page_size: number; total: number };
const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

export class ApiError extends Error {
  constructor(message: string, public readonly status: number) { super(message); this.name = "ApiError"; }
}
async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try { response = await fetch(`${API_URL}${path}`, init); }
  catch { throw new ApiError("Could not reach ImageMatch. Check your connection and try again.", 0); }
  const raw = await response.text();
  let body: Record<string, unknown> = {};
  try { body = raw ? JSON.parse(raw) as Record<string, unknown> : {}; } catch { /* use generic response below */ }
  if (!response.ok) {
    const detail = typeof body.detail === "string" ? body.detail : response.status === 401 ? "Your session or access code is invalid. Please sign in again." : response.status === 413 ? "This upload is too large." : response.status === 429 ? "Too many requests. Wait a moment and try again." : `Request failed (${response.status}).`;
    throw new ApiError(detail, response.status);
  }
  return body as T;
}
const json = (method: string, value?: unknown, token?: string): RequestInit => ({ method, headers: { ...(value === undefined ? {} : { "Content-Type": "application/json" }), ...(token ? { Authorization: `Bearer ${token}` } : {}) }, ...(value === undefined ? {} : { body: JSON.stringify(value) }) });

export async function compareImages(first: File, second: File): Promise<CompareResult> {
  const form = new FormData(); form.append("first", first); form.append("second", second);
  return request<CompareResult>("/api/v1/compare", { method: "POST", body: form });
}
export const listEvents = (page = 1) => request<Page<EventRecord>>(`/api/v1/events?page=${page}&page_size=50`);
export const getEvent = (id: string) => request<{ event: EventRecord; challenge: Challenge | null }>(`/api/v1/events/${encodeURIComponent(id)}`);
export const registerParticipant = (id: string, display_name: string) => request<Participant>(`/api/v1/events/${encodeURIComponent(id)}/register`, json("POST", { display_name }));
export const submitImage = (id: string, file: File, code: string, key: string) => { const form = new FormData(); form.append("image", file); return request<{ submission_id: string; score: number; classification: string; metrics: Record<string, number>; status: string }>(`/api/v1/events/${encodeURIComponent(id)}/submit`, { method: "POST", headers: { "X-Participant-Code": code, "Idempotency-Key": key }, body: form }); };
export const participantHistory = (id: string, code: string) => request<{ items: Submission[] }>(`/api/v1/events/${encodeURIComponent(id)}/me/submissions`, { headers: { "X-Participant-Code": code } });
export const getLeaderboard = (id: string) => request<Page<LeaderboardEntry>>(`/api/v1/events/${encodeURIComponent(id)}/leaderboard?page_size=100`);
export const getAdminEvents = (token: string) => request<{ items: EventRecord[] }>("/api/v1/admin/events", { headers: { Authorization: `Bearer ${token}` } });
export const getAdminEvent = (id: string, token: string) => request<{ event: EventRecord; challenge: Challenge | null }>(`/api/v1/admin/events/${encodeURIComponent(id)}`, { headers: { Authorization: `Bearer ${token}` } });
export const createEvent = (token: string, values: Pick<EventRecord, "name" | "description" | "starts_at" | "ends_at" | "max_attempts">) => request<EventRecord>("/api/v1/admin/events", json("POST", values, token));
export const updateEvent = (id: string, token: string, values: Partial<Pick<EventRecord, "name" | "description" | "starts_at" | "ends_at" | "max_attempts" | "status" | "reference_visibility">>) => request<EventRecord>(`/api/v1/admin/events/${encodeURIComponent(id)}`, json("PATCH", values, token));
export const uploadReference = (id: string, token: string, file: File) => { const form = new FormData(); form.append("image", file); return request<Challenge>(`/api/v1/admin/events/${encodeURIComponent(id)}/reference`, { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: form }); };
export const getModerationQueue = (id: string, token: string, status = "pending") => request<Page<Submission>>(`/api/v1/admin/events/${encodeURIComponent(id)}/submissions?status=${status}&page_size=100`, { headers: { Authorization: `Bearer ${token}` } });
export const moderateSubmission = (eventId: string, submissionId: string, token: string, status: "verified" | "rejected") => request<Submission>(`/api/v1/admin/events/${encodeURIComponent(eventId)}/submissions/${encodeURIComponent(submissionId)}`, json("PATCH", { status }, token));

export async function supabasePasswordLogin(email: string, password: string) {
  const base = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const key = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
  if (!base || !key) throw new ApiError("Organizer sign-in is not configured. Set the public Supabase URL and anon key.", 503);
  let response: Response;
  try { response = await fetch(`${base.replace(/\/$/, "")}/auth/v1/token?grant_type=password`, { method: "POST", headers: { "Content-Type": "application/json", apikey: key }, body: JSON.stringify({ email, password }) }); }
  catch { throw new ApiError("Could not reach the sign-in service.", 0); }
  const data = await response.json();
  if (!response.ok) throw new ApiError(typeof data.msg === "string" ? data.msg : typeof data.message === "string" ? data.message : "Email or password was not accepted.", response.status);
  return { access_token: data.access_token as string, refresh_token: data.refresh_token as string, expires_at: Date.now() + Number(data.expires_in ?? 3600) * 1000, user: data.user as { id: string; email?: string } };
}
export async function refreshSupabaseSession(refreshToken: string) {
  const base = process.env.NEXT_PUBLIC_SUPABASE_URL; const key = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
  if (!base || !key) throw new ApiError("Organizer sign-in is not configured.", 503);
  const response = await fetch(`${base.replace(/\/$/, "")}/auth/v1/token?grant_type=refresh_token`, { method: "POST", headers: { "Content-Type": "application/json", apikey: key }, body: JSON.stringify({ refresh_token: refreshToken }) });
  const data = await response.json(); if (!response.ok) throw new ApiError("Your organizer session expired. Please sign in again.", 401);
  return { access_token: data.access_token as string, refresh_token: data.refresh_token as string, expires_at: Date.now() + Number(data.expires_in ?? 3600) * 1000, user: data.user as { id: string; email?: string } };
}
