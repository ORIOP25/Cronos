// Bump this revision (and the ?v= values in index.html) whenever a public image
// under public/ changes: the edge worker caches versioned images as immutable.
export const PUBLIC_ASSET_REVISION = '20260921'

export function publicAsset(pathname) {
  return `${pathname}?v=${PUBLIC_ASSET_REVISION}`
}
