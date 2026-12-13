"use client";
// Single-key shortcuts (a, r, h, j, k, u, /, [, ], n, p, +, -, 0, ., ,) and their on/off switch. WCAG 2.1.4:
// a character key must be possible to turn off, so every plain-key listener asks shortcutAllowed() first.
// Chords with Ctrl, Cmd or Alt (Ctrl+Enter, Alt+Y) are not character keys and stay on.
import { useSyncExternalStore } from "react";

const KEY = "docintel.shortcuts";
const listeners = new Set<() => void>();

/** On unless the person turned them off. Read at event time, never during render on the server. */
export function shortcutsOn(): boolean {
  try { return localStorage.getItem(KEY) !== "off"; } catch { return true; }
}

export function setShortcutsOn(on: boolean) {
  try { localStorage.setItem(KEY, on ? "on" : "off"); } catch { /* private mode: lasts for this page only */ }
  listeners.forEach((l) => l());
}

const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l); }; };
/** For hiding key hints. The server renders them; the client corrects after hydration if they are off. */
export const useShortcutsOn = () => useSyncExternalStore(subscribe, shortcutsOn, () => true);

/** True while someone is typing: in a field, a select or editable text. */
export function typingIn(target: EventTarget | null): boolean {
  const t = target instanceof Element ? target : null;
  return !!t?.closest("input, textarea, select, [contenteditable]:not([contenteditable='false'])");
}

/** May a plain-key shortcut act on this event? Off, modified, composing, typing or a dialog open all say no. */
export function shortcutAllowed(e: KeyboardEvent): boolean {
  if (!shortcutsOn() || e.defaultPrevented || e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return false;
  if (typingIn(e.target)) return false;
  return !document.querySelector("dialog[open]");
}
