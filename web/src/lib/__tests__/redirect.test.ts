import { safeNext } from "@/lib/redirect";

const O = "https://docintel.example";

test.each([
  ["/files/3?x=1#a", "/files/3?x=1#a"],
  ["/files", "/files"],
  [null, "/files"],
  ["", "/files"],
  ["/%09/evil.com", "/%09/evil.com"], // still encoded: a path on this site
  ["/\t/evil.com", "/files"],
  ["/%5Cevil.com", "/%5Cevil.com"], // stays a same-origin path, never leaves the site
  ["//evil.com", "/files"],
  ["/\\evil.com", "/files"],
  ["javascript:alert(1)", "/files"],
  ["https://evil.com/files", "/files"],
  ["https://docintel.example/files/9", "/files/9"],
])("safeNext(%j)", (next, expected) => {
  expect(safeNext(next, O)).toBe(expected);
});

test.each(["/%09/evil.com", "/%5C/evil.com", "%2F%2Fevil.com", "/%0A/evil.com", "javascript%3Aalert(1)", "https%3A%2F%2Fevil.com"])(
  "?next=%s as the login page reads it stays on this site", (raw) => {
    const out = safeNext(new URLSearchParams(`next=${raw}`).get("next"), O);
    expect(new URL(out, O).origin).toBe(O);
    expect(out).toBe("/files");
  },
);
