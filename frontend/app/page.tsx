import Link from "next/link";
import type { ReactNode } from "react";

const AGENTS = [
  ["Support Supervisor", "Classifies the ticket into one of 10 categories and sets its severity."],
  ["Customer Agent", "Loads the customer, plan, workspace, history and memory notes."],
  ["Knowledge Agent", "Finds help articles with citations and similar resolved cases."],
  ["Troubleshooting Agent", "Lists probable causes and numbered steps, and checks service status."],
  ["Resolution Agent", "Writes the resolution plan, the customer reply and internal notes."],
  ["Escalation Agent", "Sends policy cases to a named team. Rules always win over the model."],
];

const FEATURES: [string, string, string][] = [
  ["Human approval", "Refunds and account changes pause the workflow until a person approves or rejects.", "M9 12l2 2 4-4M12 3l8 3v6c0 4.5-3.2 8-8 9-4.8-1-8-4.5-8-9V6l8-3z"],
  ["Knowledge base", "Hybrid search over help articles, with a source cited for every piece of evidence.", "M4 5a2 2 0 012-2h13v16H6a2 2 0 00-2 2V5zM8 7h7M8 11h7"],
  ["Rules first, AI second", "Disputes, deletions, security, data loss and legal cases are decided by fixed rules, not by the model.", "M12 3l10 18H2L12 3zM12 10v5M12 18h.01"],
  ["Audit trail", "Every step, tool call and model call is recorded with its timing, so each decision can be inspected.", "M9 5h10v16H5V5h4M9 3h6v4H9V3zM9 12h6M9 16h6"],
];

const STEPS = ["Understand", "Classify", "Investigate", "Retrieve", "Troubleshoot", "Decide", "Approve", "Resolve"];

function Icon({ d }: { d: string }) {
  return (
    <svg aria-hidden viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
      <path d={d} />
    </svg>
  );
}

function Cta({ href, children, light }: { href: string; children: ReactNode; light?: boolean }) {
  return (
    <Link
      href={href}
      className={
        light
          ? "rounded-lg border border-white/20 px-5 py-3 text-sm font-semibold text-white transition hover:bg-white/10 focus:outline-none focus-visible:ring-2 focus-visible:ring-white"
          : "rounded-lg bg-brand px-5 py-3 text-sm font-semibold text-white shadow-sm transition hover:bg-brand-dark focus:outline-none focus-visible:ring-2 focus-visible:ring-white"
      }
    >
      {children}
    </Link>
  );
}

export default function Home() {
  return (
    <div className="min-h-screen bg-ink-side text-white">
      <header className="mx-auto flex max-w-6xl items-center justify-between px-6 py-5">
        <div className="flex items-center gap-2.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand text-sm font-bold">C</span>
          <span className="text-lg font-bold tracking-tight">CloudDesk</span>
        </div>
        <nav aria-label="Page" className="hidden items-center gap-7 text-sm text-slate-400 md:flex">
          <a href="#agents" className="hover:text-white">Agents</a>
          <a href="#features" className="hover:text-white">Features</a>
          <a href="#how" className="hover:text-white">How it works</a>
        </nav>
        <Cta href="/login">Open console</Cta>
      </header>

      <section className="mx-auto grid max-w-6xl items-center gap-12 px-6 pb-20 pt-16 lg:grid-cols-2">
        <div>
          <p className="mb-4 inline-block rounded-full border border-white/15 px-3 py-1 text-xs font-medium text-slate-300">
            Autonomous customer support and resolution
          </p>
          <h1 className="text-5xl font-bold leading-[1.1] tracking-tight">
            Support tickets, investigated by AI.{" "}
            <span className="text-indigo-400">Decided by people.</span>
          </h1>
          <p className="mt-6 max-w-lg text-lg text-slate-400">
            A ticket arrives. Six specialist agents understand it, research it and propose a fix. A human approves
            anything that costs money or touches an account.
          </p>
          <div className="mt-8 flex flex-wrap gap-3">
            <Cta href="/login">Open the console</Cta>
            <Cta href="#how" light>See how it works</Cta>
          </div>
        </div>

        <div className="rounded-2xl border border-white/10 bg-white/5 p-5 shadow-2xl" aria-label="Example ticket workflow">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <div className="text-xs text-slate-500">CD-1002</div>
              <div className="font-semibold">Refund: charged for 8 seats, we only use 5</div>
            </div>
            <span className="rounded-full bg-purple-500/20 px-2.5 py-0.5 text-xs font-semibold text-purple-300">
              Waiting for approval
            </span>
          </div>
          <ul className="space-y-2 text-sm">
            {["Understand", "Classify severity", "Find evidence", "Plan resolution", "Risk check"].map((s) => (
              <li key={s} className="flex items-center justify-between rounded-lg bg-white/5 px-3 py-2">
                <span className="flex items-center gap-2.5">
                  <span className="h-2 w-2 rounded-full bg-emerald-400" />
                  {s}
                </span>
                <span className="text-xs text-slate-500">Done</span>
              </li>
            ))}
            <li className="flex items-center justify-between rounded-lg border border-purple-400/40 bg-purple-500/10 px-3 py-2">
              <span className="flex items-center gap-2.5">
                <span className="h-2 w-2 rounded-full bg-purple-400" />
                Human approval
              </span>
              <span className="text-xs text-purple-300">Waiting for a human</span>
            </li>
          </ul>
          <div className="mt-4 flex gap-2">
            <span className="rounded-lg bg-brand px-4 py-2 text-sm font-medium">Approve</span>
            <span className="rounded-lg bg-white/10 px-4 py-2 text-sm font-medium">Reject</span>
          </div>
        </div>
      </section>

      <section aria-label="Project in numbers" className="border-y border-white/10 bg-white/5">
        <dl className="mx-auto grid max-w-6xl grid-cols-2 gap-6 px-6 py-10 text-center md:grid-cols-5">
          {[
            ["6", "AI agents"],
            ["10", "ticket categories"],
            ["15", "help articles"],
            ["6", "policy rules"],
            ["8", "workflow steps"],
          ].map(([n, l]) => (
            <div key={l}>
              <dt className="text-sm text-slate-400">{l}</dt>
              <dd className="mt-1 text-4xl font-bold tracking-tight text-indigo-300">{n}</dd>
            </div>
          ))}
        </dl>
      </section>

      <section aria-label="Product screenshots" className="mx-auto max-w-6xl px-6 py-20">
        <h2 className="text-3xl font-bold tracking-tight">The console</h2>
        <p className="mt-2 max-w-2xl text-slate-400">Real screens from the app, running on the demo data.</p>
        <div className="mt-10 grid gap-6 lg:grid-cols-2">
          {[
            ["/screens/dashboard.png", "Dashboard with queue counts, severity and category charts"],
            ["/screens/ticket.png", "Ticket page with the AI workflow waiting for approval"],
          ].map(([src, alt]) => (
            <figure key={src} className="overflow-hidden rounded-xl border border-white/10 bg-white/5 shadow-2xl">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={src} alt={alt} className="w-full" />
              <figcaption className="px-4 py-3 text-sm text-slate-400">{alt}</figcaption>
            </figure>
          ))}
        </div>
      </section>

      <section id="agents" className="bg-slate-100 py-20 text-slate-900">
        <div className="mx-auto max-w-6xl px-6">
          <h2 className="text-3xl font-bold tracking-tight">Six agents, one workflow</h2>
          <p className="mt-2 max-w-2xl text-slate-500">Each agent has one job. They run in order inside a LangGraph workflow.</p>
          <div className="mt-10 grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
            {AGENTS.map(([name, text], i) => (
              <div key={name} className="rounded-xl border border-slate-200/80 bg-white p-6 shadow-card">
                <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-brand-soft text-sm font-bold text-brand">
                  {i + 1}
                </span>
                <h3 className="mt-4 font-semibold">{name}</h3>
                <p className="mt-1 text-sm text-slate-500">{text}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section id="features" className="mx-auto max-w-6xl px-6 py-20">
        <h2 className="text-3xl font-bold tracking-tight">Built to be trusted</h2>
        <div className="mt-10 grid gap-5 sm:grid-cols-2">
          {FEATURES.map(([title, text, d]) => (
            <div key={title} className="flex gap-4 rounded-xl border border-white/10 bg-white/5 p-6">
              <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-brand text-white">
                <Icon d={d} />
              </span>
              <div>
                <h3 className="font-semibold">{title}</h3>
                <p className="mt-1 text-sm text-slate-400">{text}</p>
              </div>
            </div>
          ))}
        </div>
      </section>

      <section id="how" className="border-t border-white/10 py-20">
        <div className="mx-auto max-w-6xl px-6">
          <h2 className="text-3xl font-bold tracking-tight">How a ticket is resolved</h2>
          <ol className="mt-10 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {STEPS.map((s, i) => (
              <li key={s} className="flex items-center gap-3 rounded-xl bg-white/5 px-4 py-4">
                <span className="flex h-7 w-7 items-center justify-center rounded-full bg-brand text-xs font-bold">{i + 1}</span>
                <span className="font-medium">{s}</span>
              </li>
            ))}
          </ol>
          <div className="mt-14 rounded-2xl bg-brand p-10 text-center">
            <h2 className="text-2xl font-bold">See it on a real ticket</h2>
            <p className="mx-auto mt-2 max-w-md text-indigo-100">Sign in with a demo user and run the AI workflow.</p>
            <div className="mt-6 flex justify-center">
              <Link href="/login" className="rounded-lg bg-white px-6 py-3 text-sm font-semibold text-brand hover:bg-indigo-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-white">
                Open the console
              </Link>
            </div>
          </div>
        </div>
      </section>

      <footer className="border-t border-white/10 py-10">
        <div className="mx-auto flex max-w-6xl flex-col items-center justify-between gap-4 px-6 text-sm text-slate-500 md:flex-row">
          <div className="flex items-center gap-2.5 text-slate-300">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-brand text-xs font-bold text-white">C</span>
            <span className="font-semibold">CloudDesk</span>
          </div>
          <p className="text-center text-xs">Runs offline in demo mode with a fake model. All integrations are mocks.</p>
          <div className="flex gap-5">
            <a href="#agents" className="hover:text-white">Agents</a>
            <a href="#features" className="hover:text-white">Features</a>
            <Link href="/login" className="hover:text-white">Console</Link>
          </div>
        </div>
      </footer>
    </div>
  );
}
