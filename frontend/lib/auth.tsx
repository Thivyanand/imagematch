"use client";
import { createContext, useContext, useEffect, useMemo, useState, useCallback } from "react";
import { refreshSupabaseSession, supabasePasswordLogin } from "./api";

type Session = { access_token: string; refresh_token: string; expires_at: number; user: { id: string; email?: string } };
type AuthValue = { session: Session | null; ready: boolean; signIn(email: string, password: string): Promise<void>; signOut(): void; accessToken(): Promise<string | null> };
const AuthContext = createContext<AuthValue | null>(null);
const SESSION_KEY = "imagematch.organizer.session";
export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [session, setSession] = useState<Session | null>(null); const [ready, setReady] = useState(false);
  useEffect(() => { Promise.resolve().then(() => { try { const value = sessionStorage.getItem(SESSION_KEY); if (value) setSession(JSON.parse(value) as Session); } catch { sessionStorage.removeItem(SESSION_KEY); } finally { setReady(true); } }); }, []);
  function save(value: Session | null) { setSession(value); if (value) sessionStorage.setItem(SESSION_KEY, JSON.stringify(value)); else sessionStorage.removeItem(SESSION_KEY); }
  const accessToken = useCallback(async () => { if (!session) return null; if (session.expires_at > Date.now() + 60_000) return session.access_token; try { const renewed = await refreshSupabaseSession(session.refresh_token); save(renewed); return renewed.access_token; } catch { save(null); return null; } }, [session]);
  const value = useMemo<AuthValue>(() => ({ session, ready, signIn: async (email, password) => save(await supabasePasswordLogin(email, password)), signOut: () => save(null), accessToken }), [session, ready, accessToken]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}
export function useAuth() { const value = useContext(AuthContext); if (!value) throw new Error("AuthProvider is missing"); return value; }
