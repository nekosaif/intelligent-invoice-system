import { ERROR_MESSAGES, errorMessage, rejectedReason } from "@/lib/errors";
import { STAGE_LABELS } from "@/lib/labels";

// Copied from the contract on purpose: if the backend list grows, this list and the map must both change.
const PARSER_REJECTS = ["unsupported_type", "too_large", "too_many_pages", "encrypted", "corrupt", "empty", "zip_bomb", "macro_enabled", "pixel_bomb"];
// Every pipeline code named in docs/design/contracts.md §3 and the plan's Shared Contracts.
const PIPELINE = ["busy", "bad_range", "ocr_unavailable", "llm_timeout", "llm_refused", "llm_invalid_output", "llm_bad_request", "llm_batch_error", "parser_overloaded"];
const SESSION = ["invalid_credentials", "rate_limited", "unauthorized", "forbidden", "network"];

test.each([...PARSER_REJECTS, ...PIPELINE, ...SESSION])("%s has a human sentence", (code) => {
  const text = (ERROR_MESSAGES as Record<string, string | undefined>)[code];
  expect(text).toBeTruthy();
  expect(text).toMatch(/^[A-Z].*\.$/);
  expect(text).not.toContain("_");
});

test("encrypted sentence is exact", () => {
  expect(errorMessage("encrypted")).toBe("Password-protected PDF. Remove the password and upload again.");
});

// Cloud-mode key codes name the secret file, so they are checked exactly instead of by the no-underscore rule.
test("a missing cloud key says how to configure it", () => {
  expect(errorMessage("llm_no_credentials")).toBe("Cloud model not configured: set the anthropic_api_key secret or use local mode.");
});

test("a rejected cloud key is not blamed on document length", () => {
  expect(errorMessage("llm_auth")).toMatch(/^The cloud model rejected the API key\..*\.$/);
  expect(errorMessage("llm_auth")).not.toMatch(/too long/);
});

test("unknown codes still read as a sentence, keep the code, and suit any screen", () => {
  expect(errorMessage("weird_new_code")).toBe("Something went wrong (weird_new_code). Try again, or tell an admin if it keeps happening.");
});

test("stage names match the brief", () => {
  expect(STAGE_LABELS).toMatchObject({
    inspect: "Checking file", acquire: "Reading pages", segment: "Finding documents",
    extract: "Extracting", validate: "Checking", index: "Indexing",
  });
});

const REVIEW = ["version_conflict", "precondition_required", "open_errors", "not_found"];
test.each(REVIEW)("review code %s has a human sentence", (code) => {
  expect(errorMessage(code)).not.toMatch(/Something went wrong/);
  expect(errorMessage(code)).toMatch(/^[A-Z][^_]*\.$/);
});

test.each(["not_in_evidence", "unknown_line", "ambiguous_symbol", "invalid_value", "not_visible"])("rejected reason %s has a sentence", (r) => {
  expect(rejectedReason(r)).toMatch(/^[A-Z][^_]*\.$/);
});

test("a null field with no candidate was not found", () => {
  expect(rejectedReason(undefined)).toBe("Not found on the page.");
  expect(rejectedReason("brand_new_reason")).toMatch(/^The value read was set aside/);
});
