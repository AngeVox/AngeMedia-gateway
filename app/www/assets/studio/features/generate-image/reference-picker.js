import { el, mount } from '../../components/dom.js';
import { button } from '../../components/buttons.js';
import { input, select } from '../../components/forms.js';
import { t } from '../../i18n.js';
import { api } from '../../api.js';
import { createModal } from '../../components/modal.js?v=web-studio-2j';
import { ASSET_PAGE_SIZE, loadImageReferenceAssets } from './reference-assets.js';

let previewGroup = 0;
const raster = value => /\.(?:png|jpe?g|webp|avif|gif)$/i.test(value || '');

// Large previews load originals only on explicit disclosure. The cards use
// authenticated, bounded derivatives rather than downloading the source files.
function thumb(item) {
  const href = raster(item.value) && api.assetUrl(item.value, { thumbnail: true });
  const frame = el('div', {class:'reference-thumbnail'});
  const unavailable = () => mount(frame, el('span', {class:'reference-thumb-empty'}, t('picker.previewUnavailable')));
  if (!href) unavailable();
  else mount(frame, el('img', {src:href, alt:'', loading:'lazy', decoding:'async', onerror:unavailable}));
  return frame;
}

// Choices are the form value; browsing and changing pages never change that value.
export function createReferencePicker({ name, multiple = false, dataset = {}, initial = [], accepts = () => true,
  load = loadImageReferenceAssets } = {}) {
  const groupName = 'asset-picker-preview-' + (++previewGroup);
  const seeded = initial.filter(accepts);
  const control = select([...(multiple ? [] : [{ value: '', label: '' }]), ...seeded], { name, multiple, dataset, hidden: true });
  const selectedLabel = el('p', {class:'reference-selected-title', role:'status'});
  const dialogCount = el('p', {class:'reference-dialog-count', role:'status'});
  const summary = el('div', { class: 'reference-selected-grid' });
  const list = el('div', { class: 'asset-picker-results', role: 'group', ariaLabel: t('picker.results') });
  const status = el('p', { class: 'field-help', role: 'status' });
  const queryInput = input({ type: 'search', maxLength: 120, ariaLabel: t('picker.searchHint'), placeholder: t('picker.searchHint') });
  const action = (key, fn) => button(t(key), { size: 'sm', onClick: fn });
  const find = action('picker.search', () => go(0, queryInput.value.trim(), true));
  const prev = action('picker.prev', () => go(Math.max(0, current.offset - ASSET_PAGE_SIZE), current.query));
  const next = action('picker.next', () => go(current.offset + ASSET_PAGE_SIZE, current.query));
  const retry = action('picker.retry', () => { if (failed) go(failed.offset, failed.query, true); });
  const toggle = action('picker.open', open);
  toggle.setAttribute('aria-expanded', 'false');
  toggle.setAttribute('aria-haspopup', 'dialog');
  toggle.setAttribute('aria-controls', groupName + '-gallery');
  const body = el('div', { class: 'reference-library', id:groupName+'-gallery', hidden: true },
    el('div',{class:'reference-library-search'}, queryInput, find),
    el('div',{class:'reference-library-toolbar'}, status, el('div',{class:'action-row'},prev,next,retry)),
    list);
  let current = null, request = null, failed = null, drawnPage = null, drawnRows = [];
  let dialog = null, largePreview = null, host = null, roleLabel = '';
  const cache = new Map();
  // Metadata belongs to selected paths, not the generated filename or UI label.
  const known = new Map(seeded.map(item=>[item.value,item]));
  const chosen = () => Array.from(control.selectedOptions || []).filter(o => o.value);
  const selectedItems = () => chosen().map(o => known.get(o.value) || {value:o.value,label:o.textContent});

  function syncSummary() {
    const items = selectedItems();
    const count = t('picker.selectedCount').replace('{count}', String(items.length));
    selectedLabel.textContent = dialogCount.textContent = count;
    if (!items.length) {
      mount(summary, el('div',{class:'reference-empty'}, t('picker.noSelection')));
      return;
    }
    mount(summary, ...items.map((item,index)=>{
      const remove = button(t('picker.remove'), {size:'sm', onClick: () => {
        change(item,false); toggle.focus?.();
      }});
      remove.setAttribute('aria-label', t('picker.remove') + ': ' + item.label);
      return el('article',{class:'reference-selected-card'},
        thumb(item),
        el('div',{class:'reference-card-meta'},
          el('span',{class:'reference-card-order'}, String(index+1).padStart(2,'0')),
          el('span',{class:'reference-card-name', title:item.label},item.label)),
        el('div',{class:'reference-card-actions'}, remove,
          multiple && index>0 ? button(t('picker.moveEarlier'),{size:'sm',onClick:()=>move(index,-1)}) : null),
        previewButton(item));
    }));
  }
  function writeChoices(items) {
    const keep = new Set(items.map(row=>row.value));
    // Retain metadata only for actual selections and the current page.
    for (const value of known.keys()) if (!keep.has(value)) known.delete(value);
    items.forEach(row=>known.set(row.value,row));
    mount(control, ...(multiple ? [] : [el('option', {value:''}, '')]), ...items.map(row => el('option', { value:row.value, selected:true }, row.label)));
    if (!multiple) control.value = items[0]?.value || '';
    syncSummary(); draw();
    control.dispatchEvent(new Event('change', {bubbles:true}));
  }
  function change(item, on) {
    const items = selectedItems().filter(row => row.value !== item.value && (multiple || !on));
    if (on) items.push(item);
    writeChoices(items);
  }
  function move(index, direction) {
    const items = selectedItems(), next = index+direction;
    if (next<0 || next>=items.length) return;
    [items[index],items[next]]=[items[next],items[index]];
    writeChoices(items);
    // Re-rendered cards restore a predictable focus target.
    toggle.focus?.();
  }
  function draw() {
    const selection = selectedItems().map(item=>item.value);
    if (drawnPage !== current) {
      drawnPage = current;
      drawnRows = (current?.items || []).map(item => {
        const check = el('input', {type:'checkbox', checked:selection.includes(item.value)});
        const order = el('span',{class:'reference-grid-order',ariaHidden:true});
        check.setAttribute('aria-label', item.label);
        check.addEventListener('change', () => {
          change(item, check.checked);
          // Selection updates are in place; keyboard focus stays on this checkbox.
          check.focus?.();
        });
        const row = el('div', {class:'asset-picker-entry'},
          el('label', {class:'asset-picker-row'}, thumb(item),
            el('div',{class:'reference-grid-label'}, check, el('span',{class:'reference-grid-name',title:item.label},item.label),order)),
          previewButton(item));
        return {row,check,order,item};
      });
      mount(list,...drawnRows.map(v=>v.row));
      list.scrollTop = 0;
    }
    for (const {row,check,order,item} of drawnRows) {
      const index=selection.indexOf(item.value);
      check.checked=index>=0;
      row.dataset.selected=index>=0?'true':'false';
      order.textContent=index>=0?String(index+1):'';
    }
    prev.disabled = !!request || !current || current.offset === 0;
    next.disabled = !!request || !current || current.offset + ASSET_PAGE_SIZE >= current.total;
    retry.hidden = !failed;
    status.textContent = request ? t('common.loading') : failed ? t('picker.error') : !current ? ''
      : current.items.length ? t('picker.page').replace('{page}', String(1 + current.offset / ASSET_PAGE_SIZE)).replace('{pages}', String(Math.ceil(current.total / ASSET_PAGE_SIZE)))
      : t('picker.empty');
  }
  async function go(offset, query, refresh = false) {
    request?.abort(); const flight = new AbortController(); request = flight; failed = null;
    const key = JSON.stringify([query, offset]); draw();
    try {
      const page = !refresh && cache.has(key) ? cache.get(key) : await load({offset, query, signal:flight.signal});
      if (request !== flight || flight.signal.aborted) return;
      current = {offset, query, total:page.total, items:page.items.filter(accepts)};
      cache.delete(key); cache.set(key, page);
      if (cache.size > 3) cache.delete(cache.keys().next().value);
    } catch (_) {
      if (request === flight && !flight.signal.aborted) failed = {offset, query};
    } finally {
      if (request === flight) { request = null; draw(); }
    }
  }
  function previewButton(item) {
    if (!raster(item.value) || !api.assetUrl(item.value, { preview: true })) return null;
    const view = button(t('picker.viewLarge'), {size:'sm',onClick:()=>showLarge(item)});
    view.setAttribute('aria-label', t('picker.viewLarge') + ': ' + item.label);
    view.className += ' reference-preview-action';
    return view;
  }
  function showLarge(item) {
    if (largePreview?.isActive()) return;
    const href = api.assetUrl(item.value, {preview: true});
    if (!href) return;
    const frame = el('div',{class:'reference-large-image',role:'status'});
    const image = el('img',{src:href,alt:item.label,decoding:'async',
      onerror:()=>mount(frame,el('p',{},t('assets.unavailable')))});
    mount(frame,image);
    const modal = createModal({title:item.label,className:'reference-large-modal',
      onClose:()=>{mount(frame);largePreview=null;}});
    largePreview = modal;
    const done = button(t('common.close'), {onClick:modal.close});
    modal.body.append(el('div',{class:'reference-dialog-head'},
      el('h2',{},item.label),done),frame);
    modal.show(done);
  }
  function finishClose() {
    largePreview?.close();
    request?.abort(); request = null; failed = null;
    body.hidden = true;
    if (host && dialog) host.appendChild(body);
    dialog = null;
    toggle.setAttribute('aria-expanded','false');
  }
  function close() {
    largePreview?.close();
    if (dialog) dialog.close();
    else finishClose();
  }
  function open() {
    if (dialog?.isActive()) return;
    const title = t('picker.libraryTitle') + (roleLabel ? ' · ' + roleLabel : '');
    const modal = createModal({title,className:'reference-library-modal',onClose:finishClose});
    dialog = modal;
    const done = button(t('picker.done'),{variant:'primary',onClick:modal.close});
    body.hidden=false;
    modal.body.append(el('div',{class:'reference-dialog-head'},
      el('div',{},el('h2',{},title),dialogCount),done),body);
    toggle.setAttribute('aria-expanded','true');
    // Focus a non-text control to avoid opening a mobile virtual keyboard on browse.
    modal.show(done);
    if (!current) go(0,queryInput.value.trim()); else draw();
  }
  queryInput.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) {e.preventDefault(); find.click();} });
  function field(label, {help = ''} = {}) {
    syncSummary(); roleLabel=label;
    host = el('div',{class:'reference-library-host',hidden:true},body);
    return el('div', {class:'field reference-picker-field span-2', role:'group', ariaLabel:label},
      el('div',{class:'reference-field-heading'},el('div',{},el('span',{class:'field-label'},label),selectedLabel),toggle),control,
      summary,host, help ? el('span',{class:'field-help'},help) : null);
  }
  function clear() {
    close(); if (multiple) Array.from(control.options).forEach(o => {o.selected=false;}); else control.value='';
    known.clear(); syncSummary(); draw();
  }
  return {control, field, close, clear};
}
