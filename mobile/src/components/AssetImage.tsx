import { Image, type ImageProps } from 'expo-image';

import { thumbPath, useAuthedSource } from '../lib/api';
import type { Asset } from '../lib/types';

type Props = Omit<ImageProps, 'source' | 'placeholder'> & {
  asset: Asset;
  size?: 'thumb' | 'preview';
  /** Show the small thumbnail while the preview loads. */
  thumbPlaceholder?: boolean;
};

/**
 * expo-image for a server thumbnail. The Bearer header comes from the auth store, so a
 * rotated access token re-renders the source instead of leaving a stale header behind.
 * The disk cache is keyed by URL, so already-cached thumbnails are not fetched again.
 */
export function AssetImage({ asset, size = 'thumb', thumbPlaceholder, ...rest }: Props) {
  const source = useAuthedSource(thumbPath(asset, size));
  const placeholder = useAuthedSource(thumbPlaceholder ? thumbPath(asset, 'thumb') : null);
  return <Image source={source} placeholder={placeholder} {...rest} />;
}
