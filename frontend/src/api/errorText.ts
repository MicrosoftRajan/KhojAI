import { ApiError } from './http';

export function duration(seconds: number): string {
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.ceil(seconds / 60);
  return minutes < 60 ? `${minutes} min` : `${Math.ceil(minutes / 60)} h`;
}

/** What to tell the user. The backend's messages for 4xx are written to be shown. */
export function errorText(error: unknown): string {
  if (!(error instanceof ApiError)) return 'Something went wrong. Please try again.';
  if (error.status === 0) return 'PatramIQ could not be reached. Check your connection.';
  if (error.status === 429) {
    return error.retryAfterS
      ? `Too many attempts. Try again in ${duration(error.retryAfterS)}.`
      : 'Too many attempts. Try again later.';
  }
  if (error.code === 'validation_error') return 'Please check what you entered.';
  // The operator has to act; trying again does not help.
  if (error.code === 'indexing_unavailable') return 'Search is not set up on this server yet.';
  if (error.status >= 500 || error.code === 'unexpected_reply') {
    const reference = error.requestId ? ` (Reference: ${error.requestId})` : '';
    return `Something went wrong on our side. Please try again.${reference}`;
  }
  return error.message;
}
