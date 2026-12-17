import React, { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
const authApi = vi.hoisted(() => ({ supabasePasswordLogin: vi.fn(), refreshSupabaseSession: vi.fn() }));
vi.mock("../lib/api", () => authApi);
import { AuthProvider, useAuth } from "../lib/auth";

function Probe() {
  const auth = useAuth(); const [value, setValue] = useState("");
  return <div><span>{auth.ready ? "ready" : "loading"}</span><span>{auth.session?.access_token ?? "signed out"}</span><button onClick={() => void auth.accessToken().then(token => setValue(token ?? "expired"))}>Access</button><button onClick={() => void auth.signIn("host@example.com", "password")}>Sign in</button><button onClick={auth.signOut}>Sign out</button><span>{value}</span></div>;
}
const stored = { access_token:"old", refresh_token:"refresh", expires_at:0, user:{ id:"organizer" } };
beforeEach(() => { vi.clearAllMocks(); sessionStorage.clear(); authApi.supabasePasswordLogin.mockResolvedValue({ access_token:"new-login", refresh_token:"refresh-2", expires_at:Date.now()+3600000, user:{id:"organizer"} }); authApi.refreshSupabaseSession.mockResolvedValue({ access_token:"renewed", refresh_token:"refresh-3", expires_at:Date.now()+3600000, user:{id:"organizer"} }); });
describe("organizer session lifecycle", () => {
  it("restores organizer session from tab session storage", async () => { sessionStorage.setItem("imagematch.organizer.session",JSON.stringify(stored)); render(<AuthProvider><Probe/></AuthProvider>); expect(await screen.findByText("old")).toBeInTheDocument(); });
  it("refreshes expired access tokens and stores the rotated token", async () => { sessionStorage.setItem("imagematch.organizer.session",JSON.stringify(stored)); render(<AuthProvider><Probe/></AuthProvider>); fireEvent.click(await screen.findByRole("button",{name:"Access"})); expect((await screen.findAllByText("renewed")).length).toBeGreaterThan(0); expect(authApi.refreshSupabaseSession).toHaveBeenCalledWith("refresh"); expect(JSON.parse(sessionStorage.getItem("imagematch.organizer.session")!).access_token).toBe("renewed"); });
  it("clears an invalid refresh session", async () => { authApi.refreshSupabaseSession.mockRejectedValue(new Error("expired")); sessionStorage.setItem("imagematch.organizer.session",JSON.stringify(stored)); render(<AuthProvider><Probe/></AuthProvider>); fireEvent.click(await screen.findByRole("button",{name:"Access"})); await waitFor(() => expect(screen.getByText("signed out")).toBeInTheDocument()); expect(sessionStorage.getItem("imagematch.organizer.session")).toBeNull(); });
  it("saves a successful sign-in and removes it on sign-out", async () => { render(<AuthProvider><Probe/></AuthProvider>); fireEvent.click(await screen.findByRole("button",{name:"Sign in"})); expect(await screen.findByText("new-login")).toBeInTheDocument(); expect(sessionStorage.getItem("imagematch.organizer.session")).toContain("new-login"); fireEvent.click(screen.getByRole("button",{name:"Sign out"})); await waitFor(() => expect(sessionStorage.getItem("imagematch.organizer.session")).toBeNull()); });
});
