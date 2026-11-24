"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { api } from "@/lib/api";
import { useAsync } from "@/lib/hooks";
import { Card, PageHeader } from "@/components/ui/Card";
import { DataState } from "@/components/ui/DataState";
import { StatusPill } from "@/components/ui/StatusPill";
import { Table, Td } from "@/components/ui/Table";
import { formatDate, humanize } from "@/lib/format";

const SEVERITY_BAR: Record<string, string> = {
  low: "bg-emerald-500",
  medium: "bg-amber-500",
  high: "bg-orange-500",
  critical: "bg-red-500",
};

function KpiCard({
  label,
  value,
  icon,
  tone,
  hint,
}: {
  label: string;
  value: ReactNode;
  icon: string;
  tone: string;
  hint: string;
}) {
  return (
    <div className="rounded-xl border border-slate-200/80 bg-white p-5 shadow-card">
      <div className="flex items-center justify-between">
        <span className="text-xs font-medium uppercase tracking-wider text-slate-500">{label}</span>
        <span className={`flex h-9 w-9 items-center justify-center rounded-lg ${tone}`}>
          <svg aria-hidden viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
            <path d={icon} />
          </svg>
        </span>
      </div>
      <div className="mt-3 text-3xl font-bold tracking-tight">{value}</div>
      <div className="mt-1 text-xs text-slate-500">{hint}</div>
    </div>
  );
}

function Bars({ data, colors }: { data: Record<string, number>; colors?: Record<string, string> }) {
  const entries = Object.entries(data).sort((a, b) => b[1] - a[1]);
  const max = Math.max(1, ...entries.map(([, n]) => n));
  if (entries.every(([, n]) => n === 0)) {
    return <p className="text-sm text-slate-500">Nothing classified yet. Run the AI workflow on a ticket.</p>;
  }
  return (
    <ul className="space-y-3">
      {entries.map(([k, n]) => (
        <li key={k}>
          <div className="mb-1 flex justify-between text-sm">
            <span className="text-slate-700">{humanize(k)}</span>
            <span className="font-semibold text-slate-900">{n}</span>
          </div>
          <div className="h-2 rounded-full bg-slate-100">
            <div
              className={`h-2 rounded-full ${colors?.[k] ?? "bg-brand"}`}
              style={{ width: `${Math.max(4, (n / max) * 100)}%` }}
            />
          </div>
        </li>
      ))}
    </ul>
  );
}

export default function DashboardPage() {
  const { data, error, loading, reload } = useAsync(() => api.dashboard(), []);
  return (
    <>
      <PageHeader title="Dashboard" subtitle="Where the queue stands right now" />
      <DataState loading={loading} error={error} onRetry={reload}>
        {data && (
          <div className="space-y-6">
            <div className="grid grid-cols-2 gap-5 lg:grid-cols-4">
              <KpiCard label="Open tickets" value={data.open_tickets} hint="Waiting for a resolution" tone="bg-indigo-50 text-indigo-600" icon="M4 6h16v4a2 2 0 000 4v4H4v-4a2 2 0 000-4V6z" />
              <KpiCard label="Resolved today" value={data.resolved_today} hint="Closed since midnight" tone="bg-emerald-50 text-emerald-600" icon="M9 12l2 2 4-4M12 3a9 9 0 100 18 9 9 0 000-18z" />
              <KpiCard label="Pending approvals" value={data.pending_approvals} hint="A person must decide" tone="bg-purple-50 text-purple-600" icon="M12 3l8 3v6c0 4.5-3.2 8-8 9-4.8-1-8-4.5-8-9V6l8-3z" />
              <KpiCard label="Open escalations" value={data.escalations_open} hint="Sent to a human team" tone="bg-red-50 text-red-600" icon="M12 3l10 18H2L12 3zM12 10v5M12 18h.01" />
            </div>
            <div className="grid gap-5 lg:grid-cols-3">
              <Card title="Tickets by severity">
                <Bars data={data.by_severity} colors={SEVERITY_BAR} />
              </Card>
              <Card title="Tickets by category">
                <Bars data={data.by_category} />
              </Card>
              <Card title="Recent AI activity">
                {data.agent_activity.length === 0 ? (
                  <p className="text-sm text-slate-500">No workflow has run yet.</p>
                ) : (
                  <ul className="space-y-3">
                    {data.agent_activity.slice(0, 6).map((e) => (
                      <li key={e.id} className="flex items-start gap-3 text-sm">
                        <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-brand" />
                        <div>
                          <div className="font-medium text-slate-800">{humanize(e.event_type)}</div>
                          <div className="text-xs text-slate-500">
                            {e.node ? humanize(e.node) : "workflow"} - {formatDate(e.created_at)}
                          </div>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </Card>
            </div>
            <Card title="Recent tickets">
              <Table headers={["Ticket", "Subject", "Status", "Severity", "Updated"]}>
                {data.recent_tickets.map((t) => (
                  <tr key={t.id} className="transition-colors hover:bg-brand-soft/50">
                    <Td>
                      <Link className="font-semibold text-brand hover:underline" href={`/tickets/${t.ticket_number}`}>
                        {t.ticket_number}
                      </Link>
                    </Td>
                    <Td>{t.subject}</Td>
                    <Td>
                      <StatusPill value={t.status} />
                    </Td>
                    <Td>
                      <StatusPill value={t.severity} />
                    </Td>
                    <Td>{formatDate(t.updated_at)}</Td>
                  </tr>
                ))}
              </Table>
            </Card>
          </div>
        )}
      </DataState>
    </>
  );
}
