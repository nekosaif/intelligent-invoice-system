// The one import point for API types. api-types.ts is (or will be) generated; the unions here
// are derived from it so regeneration never needs hand edits.
import type { DocumentSummary, FileSummary, InvoiceDetail, InvoiceSummary, Me, StageRun } from "./api-types";

export type * from "./api-types";
export type FileStatus = FileSummary["status"];
export type FileKind = NonNullable<FileSummary["kind"]>;
export type StageName = StageRun["stage"];
export type DocStatus = DocumentSummary["status"];
export type Role = Me["role"];
/** POST /files returns one FileSummary per part, in order. */
export type UploadResponse = FileSummary[];
export type FieldName = keyof InvoiceDetail["field_meta"];
export type ReviewStatus = InvoiceSummary["review_status"];
