import { api } from '../../api.js';
import { assetDisplayName, isImageAsset, safeAssetHref } from '../../lib/asset-url.js';

function dataArray(result) {
  return Array.isArray(result?.data) ? result.data : [];
}

export function imageReferenceAssets(assets = []) {
  return assets
    .filter(isImageAsset)
    .map((asset) => {
      const value = safeAssetHref(asset.url_path);
      if (!value || /\.svgz?$/i.test(value)) return null;
      return {
        id: asset.id || value,
        value,
        label: assetDisplayName(asset),
        source: asset.source || '',
      };
    })
    .filter(Boolean);
}

export async function loadImageReferenceAssets(isActive = () => true) {
  const limit = 100;
  const assets = new Map();
  for (let offset = 0; isActive(); offset += limit) {
    const result = await api.get(`/assets?media_type=image&limit=${limit}&offset=${offset}`);
    const rows = dataArray(result);
    for (const asset of imageReferenceAssets(rows)) {
      if (!assets.has(asset.value)) assets.set(asset.value, asset);
    }
    if (rows.length < limit || offset + limit >= result.total) break;
  }
  return [...assets.values()];
}
