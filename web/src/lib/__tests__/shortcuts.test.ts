import { setShortcutsOn, shortcutAllowed, shortcutsOn } from "@/lib/shortcuts";

const key = (k: string, init: KeyboardEventInit = {}, target: EventTarget = document.body) => {
  const e = new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true, ...init });
  Object.defineProperty(e, "target", { value: target });
  return e;
};
afterEach(() => localStorage.clear());

test("shortcuts are on by default and can be turned off and on", () => {
  expect(shortcutsOn()).toBe(true);
  expect(shortcutAllowed(key("a"))).toBe(true);
  setShortcutsOn(false);
  expect(shortcutsOn()).toBe(false);
  expect(shortcutAllowed(key("a"))).toBe(false);
  setShortcutsOn(true);
  expect(shortcutAllowed(key("a"))).toBe(true);
});

test("never while typing, with a modifier, composing, or with a dialog open", () => {
  const input = document.createElement("input");
  document.body.append(input);
  expect(shortcutAllowed(key("a", {}, input))).toBe(false);
  expect(shortcutAllowed(key("a", { ctrlKey: true }))).toBe(false);
  expect(shortcutAllowed(key("a", { isComposing: true }))).toBe(false);
  const d = document.createElement("dialog");
  d.setAttribute("open", "");
  document.body.append(d);
  expect(shortcutAllowed(key("a"))).toBe(false);
  d.remove(); input.remove();
});
