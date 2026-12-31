"""Appearance preference contracts independent of network and browser account state."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
THEME_MODULE = ROOT / "app" / "www" / "assets" / "studio" / "lib" / "theme.js"


class WebStudioAppearanceTest(unittest.TestCase):
    def test_migration_independent_choices_and_storage_failure(self):
        # Use the real preference module. No user credentials or API state.
        with tempfile.TemporaryDirectory(prefix="angemedia-appearance-") as tmp:
            root = Path(tmp)
            (root / "package.json").write_text('{"type":"module"}', encoding="utf-8")
            shutil.copy(THEME_MODULE, root / "theme.js")
            script = root / "appearance.mjs"
            script.write_text(textwrap.dedent("""
                import assert from 'node:assert/strict';
                const storage = new Map();
                const events = [];
                globalThis.localStorage = {
                  getItem: key => storage.get(key) ?? null,
                  setItem: (key, value) => storage.set(key, value),
                };
                globalThis.document = {
                  documentElement: {dataset: {theme: 'dark'}},
                  dispatchEvent: event => events.push([event.type,event.detail]),
                };
                globalThis.CustomEvent = class {
                  constructor(type, {detail}) { this.type = type; this.detail = detail; }
                };
                const mod = await import('./theme.js');
                assert.equal(mod.initLayout(), 'modern');
                assert.equal(storage.get('studio_layout'), 'modern');
                mod.setTheme('light');
                assert.equal(mod.initLayout(), 'modern');
                assert.equal(mod.getTheme(), 'light');
                mod.setLayout('classic');
                assert.equal(storage.get('studio_theme'), 'light');
                assert.equal(storage.get('studio_layout'), 'classic');
                assert.deepEqual(events, [['studio-layout-change','classic']]);
                mod.setTheme('dark');
                assert.equal(mod.getLayout(), 'classic');
                assert.equal(mod.setLayout('invalid'), 'classic');
                assert.equal(events.length, 1);
                storage.delete('studio_layout');
                assert.equal(mod.initLayout(), 'classic');
                storage.set('studio_theme', 'invalid');
                storage.set('studio_layout', 'malformed');
                assert.equal(mod.initLayout(), 'modern');
                assert.equal(mod.initTheme(), 'dark');
                // Blocked storage falls back safely; switching works in memory.
                globalThis.localStorage = {
                  getItem() { throw Error('blocked'); },
                  setItem() { throw Error('blocked'); },
                };
                assert.equal(mod.initLayout(), 'modern');
                assert.equal(mod.setLayout('classic'), 'classic');
                assert.equal(mod.setTheme('light'), 'light');
                assert.equal(document.documentElement.dataset.layout, 'classic');
                assert.equal(document.documentElement.dataset.theme, 'light');
            """), encoding="utf-8")
            result = subprocess.run(["node", str(script)], capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
