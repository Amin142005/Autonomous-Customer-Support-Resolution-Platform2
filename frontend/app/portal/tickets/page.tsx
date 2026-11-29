"use client";

import { useEffect, useState, type FormEvent } from "react";
import Link from "next/link";
import { ApiError, NetworkError } from "@/lib/api";
import { portalApi, type PortalTicketSummary } from "@/lib/portal-api";
import { PortalAuth } from "@/components/portal/PortalAuth";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { StatusPill } from "@/components/ui/StatusPill";
import { formatDate } from "@/lib/format";

function Tickets() {
  const [tickets, setTickets] = useState<PortalTicketSummary[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  useEffect(() => {
    portalApi
      .myTickets()
      .then((page) => setTickets(page.items))
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) return; // already redirecting
        setLoadError(err instanceof NetworkError ? "Cannot reach the API." : "Could not load your tickets.");
      });
  }, []);

  async function createTicket(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setCreateError(null);
    try {
      const ticket = await portalApi.createTicket({ subject, body });
      window.location.assign(`/portal/tickets/${ticket.id}`);
    } catch (err) {
      setBusy(false);
      if (err instanceof NetworkError) setCreateError("Cannot reach the API.");
      else if (err instanceof ApiError) setCreateError(err.detail);
      else setCreateError("Could not create the ticket.");
    }
  }

  return (
    <div className="space-y-6">
      <Card title="Open a new ticket">
        <form onSubmit={createTicket} className="space-y-3">
          {createError && <p className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{createError}</p>}
          <input
            required
            value={subject}
            onChange={(e) => setSubject(e.target.value)}
            className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-brand focus:outline-none"
            placeholder="What is going wrong? (short summary)"
          />
          <textarea
            required
            rows={4}
            value={body}
            onChange={(e) => setBody(e.target.value)}
            className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-brand focus:outline-none"
            placeholder="Describe the problem: what you tried, error messages, when it started..."
          />
          <div className="flex items-center justify-between gap-3">
            <p className="text-xs text-slate-400">Our AI replies right away; a human takes over when needed.</p>
            <Button type="submit" disabled={busy}>
              {busy ? "Sending..." : "Send ticket"}
            </Button>
          </div>
        </form>
      </Card>

      <section>
        <h2 className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-500">Your tickets</h2>
        {loadError && <p className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{loadError}</p>}
        {!loadError && tickets === null && <p className="text-sm text-slate-500">Loading...</p>}
        {!loadError && tickets !== null && tickets.length === 0 && (
          <EmptyState title="No tickets yet" description="Open your first ticket above and we will jump on it." />
        )}
        {!loadError && tickets !== null && tickets.length > 0 && (
          <ul className="space-y-2">
            {tickets.map((ticket) => (
              <li key={ticket.id}>
                <Link
                  href={`/portal/tickets/${ticket.id}`}
                  className="flex items-center justify-between gap-4 rounded-xl border border-slate-200/80 bg-white px-4 py-3 shadow-card transition-colors hover:border-brand/40"
                >
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium text-slate-900">{ticket.subject}</p>
                    <p className="mt-0.5 text-xs text-slate-500">
                      {ticket.ticket_number} · {formatDate(ticket.created_at)}
                    </p>
                  </div>
                  <StatusPill value={ticket.status} />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

export default function PortalTicketsPage() {
  return (
    <PortalAuth>
      <Tickets />
    </PortalAuth>
  );
}
