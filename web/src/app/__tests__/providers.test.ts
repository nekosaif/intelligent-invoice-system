// The back-button guard only works if its popstate listener is added before Next's router adds its own,
// which happens because the root Providers import @/lib/unsaved at module load. Keep it that way.
test("loading the root providers adds the unsaved-changes popstate listener", async () => {
  vi.resetModules();
  const add = vi.spyOn(window, "addEventListener");
  await import("@/app/providers");
  expect(add.mock.calls.map(([type]) => type)).toContain("popstate");
  add.mockRestore();
});
