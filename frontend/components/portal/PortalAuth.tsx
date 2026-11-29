"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { clearPortalToken, getPortalToken, redirectToPortalLogin } from "@/lib/portal-api";

/** Guards every portal page: no token means back to /portal/login. Also renders the portal header. */
export function PortalAuth({ children }: { children: ReactNode }) {
  const [ready, setReady] = useState(false);

  useEffect(() => {
    if (!getPortalToken()) {
      redirectToPortalLogin("signin");
      return;
    }
    setReady(true);
  }, []);

  if (!ready) return <p className="p-8 text-sm text-slate-500">Loading...</p>;

  const logout = () => {
    clearPortalToken();
    redirectToPortalLogin("signed_out");
  };

  return (
    <div className="min-h-screen bg-slate-50">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-3xl items-center justify-between px-4 py-3">
          <Link href="/portal/tickets" className="flex items-center gap-2.5">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand text-sm font-bold text-white">
              C
            </span>
            <span className="text-base font-bold tracking-tight text-slate-900">CloudDesk Support</span>
          </Link>
          <button onClick={logout} className="text-sm font-medium text-slate-500 hover:text-slate-800">
            Sign out
          </button>
        </div>
      </header>
      <main className="mx-auto max-w-3xl px-4 py-8">{children}</main>
    </div>
  );
}
