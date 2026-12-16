"use client";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, ApiError } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { safeNext } from "@/lib/redirect";

// When the open demo last sent this tab on: bounced back here within DEMO_RETRY_MS means its session did not
// take (a refused cookie), so show the form instead of looping.
const DEMO_AT = "demo-entered-at";
const DEMO_RETRY_MS = 30_000;

export default function LoginPage() {
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  // Sent here from a page (?next) on a deployment with the open demo: enter it, no click. Opened on purpose
  // (no ?next: the demo note's Sign in, after signing out) or demo off: the form. Blank until decided.
  const [form, setForm] = useState(false);
  const started = useRef(false); // strict mode runs effects twice
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const next = new URLSearchParams(window.location.search).get("next");
    const tryDemo = next !== null && Date.now() - Number(sessionStorage.getItem(DEMO_AT) ?? 0) >= DEMO_RETRY_MS;
    if (tryDemo) sessionStorage.setItem(DEMO_AT, String(Date.now()));
    (tryDemo ? api.post("/auth/demo") : Promise.reject())
      .then(() => window.location.assign(safeNext(next, window.location.origin)), () => setForm(true));
  }, []);

  async function submit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    setPending(true);
    setError(null);
    try {
      await api.post("/auth/login", { email: form.get("email"), password: form.get("password") });
      window.location.assign(safeNext(new URLSearchParams(window.location.search).get("next"), window.location.origin));
    } catch (err) {
      setError(errorMessage(err instanceof ApiError ? err.code : "network"));
      setPending(false);
      // back to the password, selected, so a retry is one retype
      const pw = document.getElementById("password") as HTMLInputElement | null;
      pw?.focus(); pw?.select();
    }
  }

  if (!form) return <main aria-busy="true" className="min-h-dvh"><title>Sign in – Docintel</title></main>;
  return (
    <main className="grid min-h-dvh place-items-center px-4">
      <title>Sign in – Docintel</title>
      <div className="w-full max-w-sm">
        <div className="mb-6 flex items-center gap-2">
          <svg aria-hidden width="20" height="20" viewBox="0 0 18 18" className="text-ledger">
            <rect x="1.5" y="1.5" width="15" height="15" rx="2" fill="none" stroke="currentColor" strokeWidth="1.5" />
            <path d="M5.5 1.5v15M5.5 7h11M5.5 11.5h11" stroke="currentColor" strokeWidth="1.5" />
          </svg>
          <span className="text-base font-semibold tracking-tight">Docintel</span>
        </div>
        <form method="post" onSubmit={submit} className="flex flex-col gap-4 rounded-xl border border-rule bg-sheet p-6">
          <h1 className="text-lg font-medium">Sign in</h1>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="email">Email</Label>
            <Input id="email" name="email" type="email" autoComplete="username" required autoFocus />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="password">Password</Label>
            <Input id="password" name="password" type="password" autoComplete="current-password" required aria-describedby={error ? "login-error" : undefined} />
          </div>
          <div aria-live="assertive">{error && <p id="login-error" className="text-meta text-alert">{error}</p>}</div>
          <Button type="submit" variant="primary" size="lg" disabled={pending}>{pending ? "Signing in" : "Sign in"}</Button>
        </form>
        <p className="mt-4 text-meta text-ink-3">Accounts are created by an admin. Ask yours if you cannot sign in.</p>
      </div>
    </main>
  );
}
