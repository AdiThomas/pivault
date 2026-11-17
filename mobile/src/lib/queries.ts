import { useInfiniteQuery } from '@tanstack/react-query';

import { api } from './api';

/** The photo timeline, fetched page by page with the server's cursor. */
export function useTimeline() {
  return useInfiniteQuery({
    queryKey: ['timeline'],
    queryFn: ({ pageParam }) => api.timeline(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
}
