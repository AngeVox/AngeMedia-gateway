const drafts = new Map();

// Plain creator parameters stay in this document and authenticated epoch only.
// No uploaded files, references, tokens or permission/grant are cached.
export function clearCreationDrafts() { drafts.clear(); }

export function openCreationDraft(kind, isCurrent) {
  for (const [key, entry] of drafts) if (!entry.isCurrent()) drafts.delete(key);
  return {
    read: () => isCurrent() ? drafts.get(kind)?.value : undefined,
    save(value) { if (isCurrent()) drafts.set(kind, { value, isCurrent }); },
  };
}

export function restoreControl(control, value) {
  if (typeof value !== 'string') return true;
  if (!control || control.disabled) return false;
  if (control.tagName === 'SELECT' && !Array.from(control.options).some(o => o.value === value && !o.disabled)) return false;
  const previous = control.value;
  control.value = value;
  if (control.value !== value || !control.checkValidity()) { control.value = previous; return false; }
  return true;
}

export function scalarControls(nodes) {
  return Object.fromEntries(Array.from(nodes)
    .filter(node => node.name && !node.disabled && !['file', 'checkbox', 'password'].includes(node.type))
    .map(node => [node.name, node.value]));
}

// All restored controls are validated against the newly loaded catalog/form.
export function restoreScalars(nodes, values = {}) {
  const controls = new Map(Array.from(nodes, node => [node.name, node]));
  const entries = Object.entries(values);
  // Some image output formats enable/disable other parameters.
  entries.sort(([key], [other]) => Number(other === 'operation_output_format') - Number(key === 'operation_output_format'));
  return entries.map(([key, value]) => {
    const control = controls.get(key);
    if (!restoreControl(control, value)) return false;
    control.dispatchEvent(new Event('change'));
    return true;
  }).every(Boolean);
}
