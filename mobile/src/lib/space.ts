import { create } from 'zustand';

// "The Pi refused an upload with 507 Insufficient Storage" — shared by backup, the transfer
// queue and the screens that show a banner. Cleared when an upload succeeds again or the
// user retries.
interface SpaceState {
  outOfSpaceAt: number | null;
}

export const OUT_OF_SPACE_MESSAGE = 'Pi is out of space';

export const useSpace = create<SpaceState>(() => ({ outOfSpaceAt: null }));

export function markOutOfSpace() {
  useSpace.setState({ outOfSpaceAt: Date.now() });
}

export function clearOutOfSpace() {
  if (useSpace.getState().outOfSpaceAt !== null) useSpace.setState({ outOfSpaceAt: null });
}
