"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ClipboardCheck, Files, Gauge, GitCompareArrows, Keyboard, LogOut, Menu, Search, X, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, BASE_PATH } from "@/lib/api";
import { useMe, useReviewCount } from "@/lib/queries";
import { setShortcutsOn, shortcutAllowed, useShortcutsOn } from "@/lib/shortcuts";
import { confirmLeave, guardClick } from "@/lib/unsaved";
import { cn, fmtInt } from "@/lib/utils";
import { Kbd } from "./kbd";
import { closeOnBackdrop, Notice } from "./ui/kit";
import { dismissAllFinished, dismissFinished, useFinished } from "@/lib/progress";
import { FILE_STATUS_LABELS } from "@/lib/labels";

const NAV: { href: string; label: string; icon: LucideIcon }[] = [
  { href: "/files", label: "Files", icon: Files },
  { href: "/review", label: "Review", icon: ClipboardCheck },
  { href: "/search", label: "Search", icon: Search },
  { href: "/reconcile", label: "Reconcile", icon: GitCompareArrows },
  { href: "/operations", label: "Operations", icon: Gauge },
];

const ROLE = { viewer: "Viewer", reviewer: "Reviewer", admin: "Admin" } as const;

/**
 * The one gate for signed-in pages: until /auth/me answers, nothing of the app renders and no page asks
 * for data, so a visitor whose session is gone never sees the shell before sign-in (a 401 sends them there).
 * Three widths, one nav. From xl a full sidebar; from lg to xl a 56px rail of icons (the review screen
 * needs the width for the page image); below lg a top bar whose Menu opens the same nav in a dialog.
 */
export function AppShell({ children }: { children: React.ReactNode }) {
  const me = useMe();
  const path = usePathname();
  const router = useRouter();
  // the menu is open for the page it was opened on; following a link closes it
  const [menuAt, setMenuAt] = useState<string | null>(null);
  const menu = menuAt === path;
  const quick = useRef<HTMLInputElement>(null);

  // "/" goes to search from anywhere: the page's own search box if it has one, else the sidebar's.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key !== "/" || !shortcutAllowed(e)) return;
      e.preventDefault();
      const own = document.querySelector<HTMLInputElement>("[data-search-box]");
      const box = own ?? (quick.current?.offsetParent ? quick.current : null);
      if (box) box.focus();
      else if (confirmLeave()) router.push("/search");
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [router]);

  if (!me.data) {
    const failed = me.isError && !(me.error instanceof ApiError && me.error.status === 401);
    return <div aria-busy={!failed} className="grid min-h-dvh place-items-center text-meta text-ink-3">{failed && "Could not reach the server. Reload to try again."}</div>;
  }
  return (
    <div className="flex min-h-dvh flex-col lg:flex-row">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-20 focus:rounded focus:bg-sheet focus:px-3 focus:py-2">Skip to content</a>

      <header className="sticky top-0 z-10 flex h-12 shrink-0 items-center gap-2 border-b border-rule bg-shade px-4 lg:hidden">
        <Mark />
        <span className="text-section font-semibold tracking-tight">Docintel</span>
        <button type="button" onClick={() => setMenuAt(path)} aria-haspopup="dialog"
          className="ml-auto inline-flex h-8 items-center gap-1.5 rounded-md px-2 text-meta text-ink-2 hover:bg-sheet hover:text-ink focus-visible:outline-2 focus-visible:outline-ledger">
          <Menu aria-hidden size={16} strokeWidth={1.5} />Menu
        </button>
      </header>
      <MenuDialog open={menu} onClose={() => setMenuAt(null)} />

      <aside className="sticky top-0 hidden h-dvh w-14 shrink-0 flex-col border-r border-rule bg-shade/60 lg:flex xl:w-56">
        <div className="flex h-14 items-center gap-2 px-4">
          <Mark />
          <span className="text-section font-semibold tracking-tight lg:max-xl:sr-only">Docintel</span>
        </div>
        <QuickSearch inputRef={quick} className="px-2 pb-3 lg:max-xl:hidden" />
        <Nav rail />
        <Footer rail />
      </aside>

      <main id="main" tabIndex={-1} className="min-w-0 flex-1 px-4 py-4 focus:outline-none lg:px-6 lg:py-6 xl:px-8">
        <div className="mx-auto max-w-[1440px]">
          <DemoNote role={me.data.role} />
          <FinishedNotices />
          {children}
        </div>
      </main>
    </div>
  );
}

/** The open demo (core DEMO_VIEWER_EMAIL) signs visitors in as a viewer: say so, and offer the real sign-in. */
function DemoNote({ role }: { role: string }) {
  const viewer = role === "viewer";
  const demo = useQuery({ queryKey: ["demo"], queryFn: () => api.get("/auth/demo").then(() => true, () => false), enabled: viewer, staleTime: Infinity });
  if (!viewer || !demo.data) return null;
  // a full load: the sign-in form starts a different session
  return (
    <p className="mb-4 text-meta text-ink-3">
      Read-only demo. <a href={`${BASE_PATH}/login`} className="rounded px-0.5 text-ink-2 underline underline-offset-2 hover:text-ink focus-visible:outline-2 focus-visible:outline-ledger">Sign in</a>
    </p>
  );
}

/** Below lg: the same nav, search and account block in a dialog. Rendered only while open, so links are never doubled. */
function MenuDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal?.();
    if (!open && d.open) d.close();
  }, [open]);
  return (
    <dialog ref={ref} onClose={onClose} onClick={closeOnBackdrop(onClose)} aria-label="Menu"
      className="fixed inset-y-0 left-0 right-auto m-0 h-dvh max-h-none w-[min(18rem,85vw)] max-w-none border-r border-rule bg-shade p-0 text-ink shadow-lg">
      {open && (
        <div className="flex h-full flex-col">
          <div className="flex h-12 items-center gap-2 px-4">
            <Mark />
            <span className="flex-1 text-section font-semibold tracking-tight">Docintel</span>
            <button type="button" onClick={onClose} aria-label="Close menu" className="grid size-8 place-items-center rounded-md text-ink-2 hover:bg-sheet hover:text-ink focus-visible:outline-2 focus-visible:outline-ledger">
              <X aria-hidden size={16} strokeWidth={1.5} />
            </button>
          </div>
          <QuickSearch className="px-2 pb-3" onDone={onClose} />
          <Nav />
          <Footer />
        </div>
      )}
    </dialog>
  );
}

function QuickSearch({ inputRef, className, onDone }: { inputRef?: React.Ref<HTMLInputElement>; className?: string; onDone?: () => void }) {
  const router = useRouter();
  const [q, setQ] = useState("");
  const on = useShortcutsOn();
  return (
    <form role="search" aria-label="Quick search" className={className}
      onSubmit={(e) => {
        e.preventDefault();
        if (!q.trim()) return;
        if (!confirmLeave()) return;
        router.push(`/search?q=${encodeURIComponent(q.trim())}&mode=hybrid`);
        setQ(""); onDone?.();
      }}>
      <div className="relative">
        <Search aria-hidden size={14} strokeWidth={1.5} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-3" />
        <input ref={inputRef} type="search" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Quick search" placeholder="Find an invoice"
          className="h-8 w-full rounded-md border border-rule bg-sheet pl-8 pr-7 text-meta text-ink placeholder:text-ink-3 focus-visible:border-ledger focus-visible:outline-2 focus-visible:outline-offset-0 focus-visible:outline-ledger/30 [&::-webkit-search-cancel-button]:appearance-none" />
        {on && !q && <Kbd aria-hidden className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2">/</Kbd>}
      </div>
    </form>
  );
}

function Nav({ rail }: { rail?: boolean }) {
  const path = usePathname();
  const waiting = useReviewCount();
  return (
    <nav aria-label="Main" className="flex flex-col gap-0.5 px-2">
      {NAV.map(({ href, label, icon: Icon }) => {
        const active = path === href || path.startsWith(`${href}/`);
        const count = href === "/review" && waiting.data ? waiting.data : null;
        return (
          <Link key={href} href={href} onClick={guardClick} aria-current={active ? "page" : undefined} title={rail ? label : undefined}
            className={cn("flex h-8 items-center gap-2.5 rounded-md px-2 text-sm focus-visible:outline-2 focus-visible:outline-ledger",
              rail && "lg:max-xl:justify-center lg:max-xl:px-0",
              active ? "bg-sheet font-medium text-ink shadow-[inset_0_0_0_1px_var(--color-rule)]" : "text-ink-2 hover:bg-sheet/70 hover:text-ink")}>
            <Icon aria-hidden size={16} strokeWidth={1.5} className="shrink-0" />
            <span className={cn(rail && "lg:max-xl:sr-only")}>{label}</span>
            {count !== null && <span className={cn("ml-auto text-xs font-normal text-ink-3", rail && "lg:max-xl:sr-only")}>{fmtInt(count)}<span className="sr-only"> waiting</span></span>}
          </Link>
        );
      })}
    </nav>
  );
}

function Footer({ rail }: { rail?: boolean }) {
  const me = useMe();
  const qc = useQueryClient();
  const on = useShortcutsOn();
  const hide = rail ? "lg:max-xl:sr-only" : "";
  async function signOut() {
    if (!confirmLeave({ unload: true })) return; // ask before the session goes, not after; the full load below must not ask again
    await api.post("/auth/logout").catch(() => undefined);
    qc.clear();
    // full load: nothing from the old session survives in memory
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.assign(`${BASE_PATH}/login`);
  }
  const item = cn("flex h-7 items-center gap-1.5 rounded px-1 text-ink-2 hover:text-ink focus-visible:outline-2 focus-visible:outline-ledger", rail && "lg:max-xl:justify-center");
  return (
    <div className={cn("mt-auto flex flex-col gap-1 border-t border-rule px-4 py-3 text-meta", rail && "lg:max-xl:px-2")}>
      {me.data && (
        <div className={cn("mb-1", hide)}>
          <div className="truncate text-ink" title={me.data.email}>{me.data.email}</div>
          <div className="text-xs text-ink-3">{ROLE[me.data.role]}</div>
        </div>
      )}
      <button type="button" onClick={signOut} title={rail ? "Sign out" : undefined} className={cn(item, "-ml-1")}>
        <LogOut aria-hidden size={14} strokeWidth={1.5} className="shrink-0" /><span className={hide}>Sign out</span>
      </button>
      <button type="button" aria-pressed={on} onClick={() => setShortcutsOn(!on)} title={rail ? "Keyboard shortcuts" : undefined} className={cn(item, "-ml-1")}>
        <Keyboard aria-hidden size={14} strokeWidth={1.5} className="shrink-0" />
        <span className={hide}>Keyboard shortcuts</span>
        <span className={cn("ml-auto text-xs text-ink-3", hide)} aria-hidden>{on ? "On" : "Off"}</span>
      </button>
    </div>
  );
}

/** A ledger page: two rules and a margin line. */
function Mark() {
  return (
    <svg aria-hidden width="18" height="18" viewBox="0 0 18 18" className="shrink-0 text-ledger">
      <rect x="1.5" y="1.5" width="15" height="15" rx="2" fill="none" stroke="currentColor" strokeWidth="1.5" />
      <path d="M5.5 1.5v15M5.5 7h11M5.5 11.5h11" stroke="currentColor" strokeWidth="1.5" />
    </svg>
  );
}

const SHOWN_FINISHED = 5;

/** Files that finished while this tab watched them (Fable S8), with a link, and the count in the tab title. */
function FinishedNotices() {
  const done = useFinished();
  useEffect(() => {
    const base = document.title.replace(/^\(\d+ finished\) /, "");
    document.title = done.length ? `(${done.length} finished) ${base}` : base;
  }, [done]);
  if (!done.length) return null;
  const hidden = done.length - SHOWN_FINISHED; // a 50-file drop must not push the page below the fold
  return (
    <div className="mb-4 flex flex-col gap-2" aria-live="polite">
      {done.slice(-SHOWN_FINISHED).map((f) => {
        const c = f.counts;
        const what = f.status === "completed" || f.status === "completed_with_errors"
          ? [c && `${fmtInt(c.total)} ${c.total === 1 ? "invoice" : "invoices"}`, c && c.needs_review > 0 && `${fmtInt(c.needs_review)} to review`].filter(Boolean).join(", ")
          : FILE_STATUS_LABELS[f.status].toLowerCase();
        return (
          <Notice key={f.id} tone={f.status === "completed" ? "done" : f.status === "completed_with_errors" ? "caution" : "alert"} role="status"
            action={<button type="button" onClick={() => dismissFinished(f.id)} className="rounded px-1 text-meta underline underline-offset-2">Dismiss</button>}>
            <Link href={`/files/${encodeURIComponent(f.id)}`} onClick={guardClick} className="font-medium underline underline-offset-2">{f.name}</Link> finished{what && `: ${what}`}.
          </Notice>
        );
      })}
      {done.length > 1 && (
        <p className="flex items-center gap-3 text-meta text-ink-2">
          {hidden > 0 && <span>{fmtInt(hidden)} more finished.</span>}
          <button type="button" onClick={dismissAllFinished} className="rounded px-1 underline underline-offset-2">Dismiss all</button>
        </p>
      )}
    </div>
  );
}
