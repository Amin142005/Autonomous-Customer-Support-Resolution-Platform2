"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ApiError, NetworkError } from "@/lib/api";
import { portalApi, type PortalTicketDetail } from "@/lib/portal-api";
import { PortalAuth } from "@/components/portal/PortalAuth";
import { Button } from "@/components/ui/Button";
import { StatusPill } from "@/components/ui/StatusPill";
import { formatDate } from "@/lib/format";

const POLL_MS = 4000;

function TicketChat() {
  const { id } = useParams<{ id: string }>();
  const [ticket, setTicket] = useState<PortalTicketDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      try {
        const detail = await portalApi.ticket(id);
        if (!cancelled) setTicket(detail);
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) return; // already redirecting
        if (!cancelled)
          setLoadError(err instanceof NetworkError ? "Cannot reach the API." : "Could not load this ticket.");
      }
    }
    load();
    const timer = setInterval(load, POLL_MS); // pick up the AI/agent reply without a refresh
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [id]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [ticket?.messages.length]);

  async function send(event: FormEvent) {
    event.preventDefault();
    const text = draft.trim();
    if (!text) return;
    setBusy(true);
    setSendError(null);
    try {
      await portalApi.sendMessage(id, text);
      setDraft("");
      setTicket(await portalApi.ticket(id));
    } catch (err) {
      if (err instanceof NetworkError) setSendError("Cannot reach the API.");
      else if (err instanceof ApiError) setSendError(err.detail);
      else setSendError("Could not send the message.");
    } finally {
      setBusy(false);
    }
  }

  if (loadError) return <p className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{loadError}</p>;
  if (!ticket) return <p className="text-sm text-slate-500">Loading...</p>;

  return (
    <div>
      <div className="mb-4">
        <Link href="/portal/tickets" className="text-sm font-medium text-brand hover:underline">
          &larr; All tickets
        </Link>
      </div>
      <div className="mb-4 flex items-start justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-slate-900">{ticket.subject}</h1>
          <p className="mt-0.5 text-xs text-slate-500">
            {ticket.ticket_number} · opened {formatDate(ticket.created_at)}
          </p>
        </div>
        <StatusPill value={ticket.status} />
      </div>

      <div className="rounded-xl border border-slate-200/80 bg-white shadow-card">
        <div className="max-h-[55vh] space-y-3 overflow-y-auto p-4">
          {ticket.messages.map((message) => {
            const mine = message.sender === "customer";
            return (
              <div key={message.id} className={mine ? "flex justify-end" : "flex justify-start"}>
                <div
                  className={
                    "max-w-[80%] whitespace-pre-wrap rounded-2xl px-4 py-2.5 text-sm " +
                    (mine
                      ? "rounded-br-sm bg-brand text-white"
                      : "rounded-bl-sm bg-slate-100 text-slate-800")
                  }
                >
                  <p className={"mb-1 text-xs font-semibold " + (mine ? "text-white/80" : "text-slate-500")}>
                    {message.sender_name} · {formatDate(message.created_at)}
                  </p>
                  {message.body}
                </div>
              </div>
            );
          })}
          <div ref={bottomRef} />
        </div>
        <form onSubmit={send} className="flex items-end gap-2 border-t border-slate-200 p-3">
          {sendError && <p className="rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700">{sendError}</p>}
          <textarea
            rows={2}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-brand focus:outline-none"
            placeholder="Write a reply..."
          />
          <Button type="submit" disabled={busy || !draft.trim()}>
            Send
          </Button>
        </form>
      </div>
    </div>
  );
}

export default function PortalTicketPage() {
  return (
    <PortalAuth>
      <TicketChat />
    </PortalAuth>
  );
}
