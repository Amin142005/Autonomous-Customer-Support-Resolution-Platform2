"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { hasRole } from "@/lib/format";
import { useAuth } from "./AuthProvider";
import { NAV_ITEMS } from "./nav";

const ICONS: Record<string, string> = {
  "/dashboard": "M3 12l9-9 9 9M5 10v10h5v-6h4v6h5V10",
  "/tickets": "M4 6h16v4a2 2 0 000 4v4H4v-4a2 2 0 000-4V6z",
  "/customers": "M16 8a4 4 0 10-8 0 4 4 0 008 0zM4 21a8 8 0 0116 0",
  "/knowledge": "M4 5a2 2 0 012-2h13v16H6a2 2 0 00-2 2V5zM8 7h7M8 11h7",
  "/escalations": "M12 3l10 18H2L12 3zM12 10v5M12 18h.01",
  "/agents": "M12 8V4M8 4h8M5 8h14v10H5V8zM9 13h.01M15 13h.01",
  "/audit": "M9 5h10v16H5V5h4M9 3h6v4H9V3zM9 12h6M9 16h6",
  "/settings": "M12 15a3 3 0 100-6 3 3 0 000 6zM19 12h2M3 12h2M12 3v2M12 19v2",
};

function Icon({ href }: { href: string }) {
  return (
    <svg
      aria-hidden
      viewBox="0 0 24 24"
      className="h-[18px] w-[18px] shrink-0"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={ICONS[href] ?? "M12 12h.01"} />
    </svg>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const { user, logout } = useAuth();
  const pathname = usePathname();
  const items = NAV_ITEMS.filter((item) => hasRole(user.role, item.minRole));
  const initials = user.full_name
    .split(" ")
    .map((p) => p[0])
    .slice(0, 2)
    .join("")
    .toUpperCase();

  return (
    <div className="flex min-h-screen">
      <aside className="sticky top-0 flex h-screen w-60 shrink-0 flex-col bg-ink-side p-4 text-slate-300">
        <div className="mb-8 flex items-center gap-2.5 px-2 pt-1">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand text-sm font-bold text-white">
            C
          </span>
          <span className="text-lg font-bold tracking-tight text-white">CloudDesk</span>
        </div>
        <nav className="space-y-1" aria-label="Main">
          {items.map((item) => {
            const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
            return (
              <Link
                key={item.href}
                href={item.href}
                className={cn(
                  "flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm transition-colors",
                  active
                    ? "bg-brand font-medium text-white shadow-sm"
                    : "text-slate-400 hover:bg-white/5 hover:text-white",
                )}
              >
                <Icon href={item.href} />
                {item.label}
              </Link>
            );
          })}
        </nav>
        <div className="mt-auto rounded-lg bg-white/5 px-3 py-2 text-xs text-slate-400">
          AI support console
          <div className="text-slate-500">Human approval on every refund</div>
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-10 flex items-center justify-end gap-3 border-b border-slate-200 bg-white/90 px-8 py-3 text-sm backdrop-blur">
          <span className="flex h-8 w-8 items-center justify-center rounded-full bg-brand-soft text-xs font-bold text-brand">
            {initials}
          </span>
          <span className="font-medium text-slate-700">{user.full_name}</span>
          <span
            data-testid="role-badge"
            className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-semibold capitalize text-slate-600"
          >
            {user.role}
          </span>
          <button onClick={logout} className="rounded-lg px-2 py-1 text-slate-500 hover:bg-slate-100 hover:text-slate-800">
            Sign out
          </button>
        </header>
        <main className="flex-1 p-8">{children}</main>
      </div>
    </div>
  );
}
