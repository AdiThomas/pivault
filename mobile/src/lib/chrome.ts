import { useEffect } from 'react';
import { create } from 'zustand';

/** Shared UI chrome state: the transfer pill hides while a selection bar is on screen. */
export const useChrome = create<{ selectionBar: boolean }>(() => ({ selectionBar: false }));

export function useSelectionBarVisible(visible: boolean) {
  useEffect(() => {
    useChrome.setState({ selectionBar: visible });
    return () => useChrome.setState({ selectionBar: false });
  }, [visible]);
}
