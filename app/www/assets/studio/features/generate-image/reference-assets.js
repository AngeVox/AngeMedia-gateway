import { api } from '../../api.js';
import { assetDisplayName, isImageAsset, safeAssetHref } from '../../lib/asset-url.js';
import { t } from '../../i18n.js';

// Only use fields the asset summary already exposes; never show a filesystem path.
function cleanLabel(value) {
  return String(value || '').replace(/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g, '').trim();
}

function readable(value) {
  return value && !/^(?:upload[_-]|generated[_-])?[0-9a-f-]{16,}(?:\.[a-z0-9]+)?$/i.test(value)
    && !/^AngeMedia\s+(?:upload|generated)\s+(?:image|video)(?:\s+\S+)?$/i.test(value)
    && !/[\\/]/.test(value);
}

function referenceLabel(asset) {
  const name = cleanLabel(asset.display_name);
  const prompt = cleanLabel(asset.prompt);
  const filename = cleanLabel(String(asset.filename || '').split(/[\\/]/).pop());
  if (readable(name)) return assetDisplayName({display_name:name});
  // Prompt is descriptive text, not a locator; filenames with opaque IDs are not meaningful.
  if (prompt) return assetDisplayName({display_name:prompt});
  if (asset.source !== 'generated' && readable(filename)) return assetDisplayName({display_name:filename});
  const date = new Date(asset.created_at || '');
  const created = Number.isNaN(date.valueOf()) ? '' : date.toLocaleString([], {year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
  return [t(asset.source==='upload' ? 'picker.untitledUpload' : 'picker.untitledWork'), created].filter(Boolean).join(' · ');
}

function dataArray(result) {
  return Array.isArray(result?.data) ? result.data : [];
}

export function imageReferenceAssets(assets = []) {
  return assets
    .filter((asset) => isImageAsset(asset) && asset.delivery_status !== 'unavailable')
    .map((asset) => {
      const value = safeAssetHref(asset.url_path);
      if (!value || /\.svgz?$/i.test(value)) return null;
      return {
        id: asset.id || value,
        value,
        label: referenceLabel(asset),
        source: asset.source || '',
      };
    })
    .filter(Boolean);
}

export const ASSET_PAGE_SIZE = 40;

export async function loadImageReferenceAssets({ offset = 0, query = '', signal } = {}) {
  const limit = ASSET_PAGE_SIZE;
  const path = `/assets?media_type=image&limit=${limit}&offset=${offset}`;
  const result = await api.get(path + (query ? '&q=' + encodeURIComponent(query) : ''), { signal });
  return { items: imageReferenceAssets(dataArray(result)), total: Number(result.total) || 0 };
}
