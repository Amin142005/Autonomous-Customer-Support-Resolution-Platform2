"use client";

import { Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ApiError, NetworkError, api, setToken } from "@/lib/api";
import { Button } from "@/components/ui/Button";

const DEMO_USERS = [
  { email: "sam.agent@clouddesk.demo", label: "Sign in as Agent (Sam)", note: "can run, approve, reply" },
  { email: "vic.viewer@clouddesk.demo", label: "Sign in as Viewer (Vic)", note: "read-only" },
  { email: "admin@clouddesk.demo", label: "Sign in as Admin", note: "everything, plus settings" },
];

const REASONS: Record<string, string> = {
  expired: "Your session expired. Please sign in again.",
  signin: "Please sign in to continue.",
  signed_out: "You have been signed out.",
};

function LoginForm() {
  const reason = useSearchParams().get("reason");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function signIn(email: string) {
    setBusy(true);
    setError(null);
    try {
      const res = await api.login({ email });
      setToken(res.access_token);
      window.location.assign("/dashboard");
    } catch (err) {
      setBusy(false);
      if (err instanceof NetworkError) setError("Cannot reach the API. Is the backend running on port 8000?");
      else if (err instanceof ApiError) setError(err.detail);
      else setError("Sign-in failed");
    }
  }

  return (
    <div className="flex min-h-screen">
      <div className="hidden w-1/2 flex-col justify-between bg-ink-side p-12 text-white lg:flex">
        <div className="flex items-center gap-2.5">
          <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-brand text-base font-bold">C</span>
          <span className="text-xl font-bold tracking-tight">CloudDesk</span>
        </div>
        <div>
          <h2 className="text-4xl font-bold leading-tight tracking-tight">
            Support tickets,
            <br />
            investigated by AI.
            <br />
            Decided by people.
          </h2>
          <p className="mt-5 max-w-md text-slate-400">
            Six specialist agents classify, research and plan a fix for every ticket. Refunds and account changes
            always wait for a human to approve.
          </p>
        </div>
        <p className="text-xs text-slate-500">Autonomous Customer Support and Resolution Platform</p>
      </div>
      <div className="flex flex-1 items-center justify-center bg-slate-100 p-6">
        <div className="w-full max-w-md rounded-2xl border border-slate-200/80 bg-white p-8 shadow-card">
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Welcome back</h1>
          <p className="mt-1 text-sm text-slate-500">Support console. Demo mode: pick a user.</p>
          {reason && REASONS[reason] && (
            <p role="status" className="mt-4 rounded-lg bg-amber-50 p-3 text-sm text-amber-800">
              {REASONS[reason]}
            </p>
          )}
          {error && (
            <p role="alert" className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-800">
              {error}
            </p>
          )}
          <div className="mt-6 space-y-4">
            {DEMO_USERS.map((u, i) => (
              <div key={u.email}>
                <Button
                  variant={i === 0 ? "primary" : "secondary"}
                  className="w-full py-2.5"
                  disabled={busy}
                  onClick={() => signIn(u.email)}
                >
                  {u.label}
                </Button>
                <p className="mt-1.5 text-center text-xs text-slate-500">{u.note}</p>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense fallback={null}>
      <LoginForm />
    </Suspense>
  );
}
