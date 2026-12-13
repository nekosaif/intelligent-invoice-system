"use client";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, ApiError } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { safeNext } from "@/lib/redirect";


export default function LoginPage() {
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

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
