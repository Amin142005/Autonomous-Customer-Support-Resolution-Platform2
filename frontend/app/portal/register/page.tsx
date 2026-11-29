"use client";

import { useState, type FormEvent } from "react";
import Link from "next/link";
import { ApiError, NetworkError } from "@/lib/api";
import { portalApi, setPortalToken } from "@/lib/portal-api";
import { Button } from "@/components/ui/Button";

export default function PortalRegisterPage() {
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [company, setCompany] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function register(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await portalApi.register({ email, password, name, company });
      setPortalToken(res.access_token);
      window.location.assign("/portal/tickets");
    } catch (err) {
      setBusy(false);
      if (err instanceof NetworkError) setError("Cannot reach the API. Is the backend running?");
      else if (err instanceof ApiError) setError(err.detail);
      else setError("Registration failed");
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
      <div className="w-full max-w-sm">
        <div className="mb-8 flex items-center justify-center gap-2.5">
          <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-brand text-base font-bold text-white">
            C
          </span>
          <span className="text-xl font-bold tracking-tight text-slate-900">CloudDesk Support</span>
        </div>
        <form onSubmit={register} className="rounded-xl border border-slate-200/80 bg-white p-6 shadow-card">
          <h1 className="text-lg font-semibold text-slate-900">Create your account</h1>
          <p className="mt-1 text-sm text-slate-500">Open tickets and follow their progress.</p>
          {error && <p className="mt-3 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}
          <label className="mt-4 block text-sm font-medium text-slate-700">
            Your name
            <input
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-brand focus:outline-none"
              placeholder="Amin Sherif"
            />
          </label>
          <label className="mt-3 block text-sm font-medium text-slate-700">
            Email
            <input
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-brand focus:outline-none"
              placeholder="you@example.com"
            />
          </label>
          <label className="mt-3 block text-sm font-medium text-slate-700">
            Company <span className="font-normal text-slate-400">(optional)</span>
            <input
              value={company}
              onChange={(e) => setCompany(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-brand focus:outline-none"
              placeholder="Your company"
            />
          </label>
          <label className="mt-3 block text-sm font-medium text-slate-700">
            Password <span className="font-normal text-slate-400">(at least 8 characters)</span>
            <input
              type="password"
              required
              minLength={8}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-brand focus:outline-none"
              placeholder="Choose a password"
            />
          </label>
          <Button type="submit" disabled={busy} className="mt-5 w-full">
            {busy ? "Creating account..." : "Create account"}
          </Button>
        </form>
        <p className="mt-4 text-center text-sm text-slate-500">
          Already have an account?{" "}
          <Link href="/portal/login" className="font-medium text-brand hover:underline">
            Sign in
          </Link>
        </p>
      </div>
    </div>
  );
}
