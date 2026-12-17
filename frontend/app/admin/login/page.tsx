"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { FormEvent, useState } from "react";
import { ArrowRight, LoaderCircle, ShieldCheck } from "lucide-react";
import { useAuth } from "../../../lib/auth";
import { Alert, PageShell } from "../../../components/Ui";
export default function AdminLogin() {
  const { signIn } = useAuth(); const router = useRouter(); const [email, setEmail] = useState(""); const [password, setPassword] = useState(""); const [error, setError] = useState(""); const [busy, setBusy] = useState(false);
  async function submit(e: FormEvent) { e.preventDefault(); if (busy) return; setBusy(true); setError(""); try { await signIn(email, password); router.replace("/admin"); } catch (e) { setError(e instanceof Error ? e.message : "Sign-in failed."); } finally { setBusy(false); } }
  return <PageShell><div className="mx-auto max-w-md rounded-3xl border border-line bg-panel/90 p-7 sm:p-9"><span className="inline-flex rounded-xl bg-orange/10 p-3 text-orange"><ShieldCheck/></span><p className="eyebrow mt-6">Organizer access</p><h1 className="mt-3 text-3xl font-semibold">Welcome back</h1><p className="mt-2 text-sm text-[#9299a7]">Sign in with your Supabase organizer account.</p><form onSubmit={submit} className="mt-7 space-y-4"><label className="block text-sm">Email<input required type="email" autoComplete="username" value={email} onChange={e => setEmail(e.target.value)} className="field mt-2"/></label><label className="block text-sm">Password<input required type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} className="field mt-2"/></label><button disabled={busy || !email || !password} className="action w-full">{busy ? <LoaderCircle className="animate-spin" size={16}/> : null} Sign in <ArrowRight size={15}/></button>{error && <Alert>{error}</Alert>}</form><Link href="/events" className="mt-6 inline-block text-sm text-[#9299a7] hover:text-orange">Return to competitions</Link></div></PageShell>;
}
