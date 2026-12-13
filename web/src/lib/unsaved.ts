"use client";
// One screen at a time can hold unsaved work (today the review screen). It registers here, and every
// way out asks first: in-app links call confirmLeave, browser back and forward are caught on popstate,
// closing or reloading the tab gets the browser's own prompt.
import { useEffect } from "react";

const MESSAGE = "You have unsaved changes on this invoice. Leave and lose them?";
let dirty: (() => boolean) | null = null;
/** Where the guarded screen lives (path and query) and its history entry, when the Navigation API says. */
let home = "";
let homeIndex: number | null = null;
let leaving = false; // a full page load the person agreed to; the tab-close prompt must not ask again
let echo = false;

type Nav = { currentEntry: { index: number } | null };
const nav = () => (globalThis as { navigation?: Nav }).navigation;
const here = () => window.location.pathname + window.location.search;

/**
 * True when it is fine to leave: nothing unsaved, or the person agreed to lose it. The guard stays on:
 * leaving in the app unmounts the screen, which clears it. `unload` marks a full page load coming next.
 */
export function confirmLeave(opts: { unload?: boolean } = {}): boolean {
  if (!dirty?.() || leaving) return true;
  if (!window.confirm(MESSAGE)) return false;
  if (opts.unload) leaving = true;
  return true;
}

/** Link onClick: stops the navigation when the person chooses to stay. */
export function guardClick(e: React.MouseEvent) {
  // A modified click opens another tab and leaves this page, and its drafts, where they are.
  if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
  if (!confirmLeave()) e.preventDefault();
}

/** Registers `isDirty` while the calling screen is mounted. Pass a stable function. */
export function useUnsavedGuard(isDirty: () => boolean) {
  useEffect(() => {
    dirty = isDirty;
    home = here();
    homeIndex = nav()?.currentEntry?.index ?? null;
    leaving = false;
    return () => { if (dirty === isDirty) dirty = null; };
  }, [isDirty]);
}

/**
 * Browser back and forward. Listeners on window run in the order they were added, whatever `capture`
 * says, and Next's router renders the previous page synchronously inside its own popstate listener.
 * So this one is added when the module loads: the root Providers import it, which runs before the
 * router's mount effect adds its listener. A refused move is stopped before the router sees it, and
 * the history position is put back; the popstate that causes is swallowed too.
 */
function onPop(e: PopStateEvent) {
  if (echo) { echo = false; e.stopImmediatePropagation(); return; }
  if (dirty && here() === home) { // a hash-only move (skip link, #main) stays on the screen
    homeIndex = nav()?.currentEntry?.index ?? homeIndex;
    return;
  }
  if (confirmLeave()) return;
  e.stopImmediatePropagation();
  const now = nav()?.currentEntry?.index;
  // With the Navigation API the exact way back is known (Back, Forward or a jump of several entries).
  // ponytail: without it a refused Forward lands one entry further on; go(1) assumes the move was Back.
  const delta = now !== undefined && homeIndex !== null ? homeIndex - now : 1;
  if (delta === 0) return; // go(0) would reload the page and lose the drafts
  echo = true;
  setTimeout(() => { echo = false; }, 1000); // if the move back had nowhere to go, do not swallow a later real move
  window.history.go(delta);
}
function onUnload(e: BeforeUnloadEvent) {
  if (!leaving && dirty?.()) { e.preventDefault(); e.returnValue = ""; }
}
if (typeof window !== "undefined") {
  window.addEventListener("popstate", onPop);
  window.addEventListener("beforeunload", onUnload);
}
