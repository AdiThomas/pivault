import { create } from 'zustand';

import type { Asset } from './types';

/**
 * The list the full-screen viewer swipes through. Screens set it right before opening an
 * asset (search results, a folder, "On this day"); the timeline is the fallback.
 */
export const useViewerList = create<{ assets: Asset[] }>(() => ({ assets: [] }));

export function setViewerList(assets: Asset[]) {
  useViewerList.setState({ assets: assets.filter((a) => a.kind !== 'file') });
}
