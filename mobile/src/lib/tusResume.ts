// Pure decision logic for resuming a tus upload, kept free of I/O so it can be unit tested.
//
// Rule: a transfer is only ever marked done with an asset id from the server.

/** What a HEAD on the upload URL told us. */
export type TusHeadResult =
  | { kind: 'gone' } // 404 / 410: the server no longer knows this upload
  | { kind: 'status'; offset: number; length: number | null; assetId: string | null };

export type TusResumeAction =
  | { action: 'done'; assetId: string } // already finished and ingested
  | { action: 'finalize' } // all bytes are there but ingest didn't finish: zero-length PATCH
  | { action: 'continue'; offset: number } // send the rest from the server's offset
  | { action: 'restart' } // create a fresh upload and start from zero
  | { action: 'fail'; reason: string };

/** Automatic restarts from zero allowed per transfer before giving up. */
export const MAX_TUS_RESTARTS = 1;

export const RESTART_EXHAUSTED_REASON =
  'Your Pi lost this upload again after restarting it once. Tap Retry to start over.';

export function decideTusResume(head: TusHeadResult, size: number, restartsSoFar: number): TusResumeAction {
  const restartOrFail = (why: string): TusResumeAction =>
    restartsSoFar < MAX_TUS_RESTARTS ? { action: 'restart' } : { action: 'fail', reason: `${why} ${RESTART_EXHAUSTED_REASON}` };

  if (head.kind === 'gone') return restartOrFail('The upload expired on your Pi.');

  const length = head.length ?? size;
  if (length !== size) return restartOrFail('The file changed since the upload started.');
  if (head.offset > length || head.offset < 0) return restartOrFail('Your Pi reported an impossible upload offset.');
  if (head.offset === length) {
    return head.assetId ? { action: 'done', assetId: head.assetId } : { action: 'finalize' };
  }
  return { action: 'continue', offset: head.offset };
}
