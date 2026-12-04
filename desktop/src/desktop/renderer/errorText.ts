/** Readable text for a caught error. Tauri commands reject with plain strings, not `Error`s. */
export function errorText(err: unknown): string {
  if (err instanceof Error) return err.message;
  if (typeof err === "string") return err;
  return String(err);
}
