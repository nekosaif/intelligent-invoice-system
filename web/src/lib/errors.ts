/** Every error code a person can meet, as one sentence that says what happened and what to do. */
export const ERROR_MESSAGES = {
  // parser reject reasons
  unsupported_type: "This file type is not supported. Upload a PDF, an image (PNG, JPEG, TIFF, WebP, GIF, BMP) or a spreadsheet (XLSX, XLS, CSV).",
  too_large: "File is over the upload size limit. Split it into smaller files and upload them.",
  too_many_pages: "PDF has more pages than the limit allows. Split it into smaller files and upload them.",
  encrypted: "Password-protected PDF. Remove the password and upload again.",
  corrupt: "File is damaged and cannot be opened. Export or scan it again, then upload the new copy.",
  empty: "File is empty. Check the original and upload it again.",
  zip_bomb: "Workbook unpacks to far more data than allowed, so it was not opened. Save it again from the source system and upload.",
  macro_enabled: "Workbook contains macros. Save it as a plain .xlsx without macros and upload again.",
  pixel_bomb: "Image resolution is above the limit. Scan at 300 DPI and upload again.",
  // pipeline codes
  busy: "File is still being processed. Wait for it to finish, then try again.",
  bad_range: "Page ranges must cover every page exactly once, in order.",
  ocr_unavailable: "The page reader was unavailable. Reprocess the file to try again.",
  llm_timeout: "Extraction took too long and was stopped. Reprocess to try again, or open its empty invoice and enter the values from the page.",
  llm_refused: "The model declined to read this document. Open its empty invoice to enter the values from the page.",
  llm_invalid_output: "Extraction returned unusable data. Reprocess to try again.",
  llm_bad_request: "The extraction request was refused, often because the document is too long. Fix the page ranges or reprocess.",
  llm_batch_error: "The extraction batch failed. Reprocess to try again.",
  llm_no_credentials: "Cloud model not configured: set the anthropic_api_key secret or use local mode.",
  llm_auth: "The cloud model rejected the API key. Put a valid key in secrets/anthropic_api_key, restart the worker, then reprocess.",
  parser_overloaded: "The file reader was overloaded. Reprocess the file to try again.",
  // produced by this UI or the auth layer
  invalid_credentials: "Email or password is incorrect.",
  rate_limited: "Too many attempts. Wait a minute and try again.",
  unauthorized: "Your session has ended. Sign in again.",
  forbidden: "Your role cannot do this. Ask an admin for reviewer access.",
  network: "Could not reach the server. Check your connection and try again.",
  // invoices and review (contracts §8)
  not_found: "This invoice does not exist or was deleted.",
  version_conflict: "Someone else changed this invoice while you were editing. It has been reloaded with their changes.",
  precondition_required: "The save was sent without a version check. This is a bug in the app, so reload the page and tell an admin.",
  open_errors: "Fix the errors on this invoice before approving it, or reject it.",
} as const;

export type ErrorCode = keyof typeof ERROR_MESSAGES;

export function errorMessage(code: string): string {
  return (ERROR_MESSAGES as Record<string, string>)[code]
    ?? `Something went wrong (${code}). Try again, or tell an admin if it keeps happening.`;
}

/** Why grounding set a model's value aside (field_meta.rejected.reason), as a sentence for the null field. */
const REJECTED: Record<string, string> = {
  not_in_evidence: "The value read was set aside because it is not in the text it pointed to.",
  unknown_line: "The value read was set aside because it pointed to a line that does not exist.",
  ambiguous_symbol: "The currency symbol could mean more than one currency, so it was not used.",
  invalid_value: "The value read is not a valid value for this field, so it was set aside.",
  not_visible: "The value read was set aside because its text is not visible on the page.",
};

export function rejectedReason(reason: string | undefined): string {
  if (reason === undefined) return "Not found on the page.";
  return REJECTED[reason] ?? `The value read was set aside (${reason}).`;
}
