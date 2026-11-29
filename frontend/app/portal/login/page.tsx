"use client";

import { Suspense, useState, type FormEvent } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ApiError, NetworkError } from "@/lib/api";
import { portalApi, setPortalToken } from "@/lib/portal-api";
import { Button } from "@/components/ui/Button";

const REASONS: Record<string, string> = {
  expired: "Your session expired. Please sign in again.",
  signin: "Please sign in to continue.",
  signed_out: "You have been signed out.",
};

function PortalLoginForm() {
  const reason = useSearchParams().get("reason");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function signIn(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await portalApi.login({ email, password });
      setPortalToken(res.access_token);
      window.location.assign("/portal/tickets");
    } catch (err) {
      setBusy(false);
      if (err instanceof NetworkError) setError("Cannot reach the API. Is the backend running?");
      else if (err instanceof ApiError && err.status === 401) setError("Wrong email or password.");
      else if (err instanceof ApiError) setError(err.detail);
      else setError("Sign-in failed");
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
        <form onSubmit={signIn} className="rounded-xl border border-slate-200/80 bg-white p-6 shadow-card">
          <h1 className="text-lg font-semibold text-slate-900">Sign in</h1>
          <p className="mt-1 text-sm text-slate-500">Track your support tickets and chat with us.</p>
          {reason && REASONS[reason] && (
            <p className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800">{REASONS[reason]}</p>
          )}
          {error && <p className="mt-3 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}
          <label className="mt-4 block text-sm font-medium text-slate-700">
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
            Password
            <input
              type="password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-brand focus:outline-none"
              placeholder="Your password"
            />
          </label>
          <Button type="submit" disabled={busy} className="mt-5 w-full">
            {busy ? "Signing in..." : "Sign in"}
          </Button>
        </form>
        <p className="mt-4 text-center text-sm text-slate-500">
          New here?{" "}
          <Link href="/portal/register" className="font-medium text-brand hover:underline">
            Create an account
          </Link>
        </p>
      </div>
    </div>
  );
}

export default function PortalLoginPage() {
  return (
    <Suspense>
      <PortalLoginForm />
    </Suspense>
  );
}
