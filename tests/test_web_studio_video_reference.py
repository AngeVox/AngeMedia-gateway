"""Generate Video reference-image UI source contracts."""
from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STUDIO = ROOT / "app" / "www" / "assets" / "studio"
VIDEO_PAGE = STUDIO / "features" / "generate-video" / "page.js"


class WebStudioVideoReferenceContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = VIDEO_PAGE.read_text(encoding="utf-8")
        cls.references = (VIDEO_PAGE.parent / "reference-payload.js").read_text(encoding="utf-8")

    def test_reuses_upload_and_asset_reference_helpers(self) -> None:
        self.assertIn("createReferenceUpload", self.source)
        self.assertIn("createReferencePicker", self.source)
        self.assertNotIn("await loadImageReferenceAssets", self.source)
        self.assertIn("referenceUpload).capture(scope.isActive)", self.source)
        self.assertIn("applyVideoReferences(payload, model, referenceValues, uploaded)", self.source)
        self.assertIn("payload.image", self.references)

    def test_has_shared_visual_picker_and_clear_control(self) -> None:
        self.assertIn("referenceAssetSelect", self.source)
        self.assertIn("singlePicker.field(", self.source)
        self.assertNotIn("referencePreviewImage", self.source)
        picker = (STUDIO / "features/generate-image/reference-picker.js").read_text(encoding="utf-8")
        self.assertIn("thumbnail: true", picker)
        self.assertIn("preview: true", picker)
        self.assertIn("referenceClear", self.source)
        self.assertNotIn("asset-card", self.source)

    def test_public_url_video_models_use_catalog_driven_enum_and_reference_controls(self) -> None:
        self.assertIn("model?.param_specs", self.source)
        self.assertIn("spec?.kind === 'enum'", self.source)
        self.assertIn("model?.ref_input_spec", self.references)
        self.assertIn("formats.includes('url')", self.references)
        self.assertIn("firstFrameUrlInput", self.source)
        self.assertIn("lastFrameUrlInput", self.source)
        self.assertIn("referenceUrlsInput", self.source)
        self.assertIn("payload.first_frame", self.references)
        self.assertIn("payload.last_frame", self.references)
        self.assertIn("payload.images", self.references)
        self.assertIn("publicReferenceUpload", self.source)
        self.assertIn("publicReferenceAssetSelect", self.source)
        self.assertIn("selectedReferences[0]", self.references)
        self.assertIn("selectedReferences[1]", self.references)
        self.assertIn("payload.mode = 'reference'", self.references)
        self.assertIn("generateVideo.relayLocalReferenceHelp", self.source)
        self.assertNotIn("agnes-video-2.5", self.source.lower())

    def test_modern_image_limit_does_not_use_total_multimodal_limit(self):
        from angemedia_gateway.providers.catalog.api import catalog_api_response
        from angemedia_gateway.providers.catalog.loader import load_provider_catalog
        from test_web_studio_generate_image_operation_controls import run_studio_module_script
        catalog = catalog_api_response(load_provider_catalog())
        script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { publicReferenceSpec, applyVideoReferences } from './studio/features/generate-video/reference-payload.js';
import { selectableVideoModels } from './studio/lib/capabilities.js';
const data=JSON.parse(fs.readFileSync(0,'utf8'));
const rows=selectableVideoModels(data).filter(m=>m.provider_id==='agnes_video');
assert.equal(rows[0].provider_model,'agnes-video-2.5-flash');
assert.equal(rows[rows.length-1].provider_model,'agnes-video-v2.0');
for(const model of rows.filter(m=>m.video_contract)){
 const images=model.video_contract.max_images;
 const refs=Array.from({length:images},(_,i)=>'https://cdn.example.test/'+i+'.png');
 const input=urls=>({assets:[],firstFrame:'',lastFrame:'',urls:urls.join('\n')});
 const payload={mode:'reference'};
 assert.equal(publicReferenceSpec(model).maxTotal,images);
 applyVideoReferences(payload,model,input(refs),[]);
 assert.equal(payload.images.length,images);
 assert.throws(()=>applyVideoReferences({mode:'reference'},model,input([...refs,'https://cdn.example.test/over.png']),[]));
}
console.log(JSON.stringify({ok:true}));
"""
        self.assertTrue(run_studio_module_script(script, catalog)["ok"])

    def test_submit_remains_manual_without_hidden_polling(self) -> None:
        self.assertIn("wait_for_completion: false", self.source)
        self.assertIn("navigate('#/jobs')", self.source)
        self.assertNotIn("setInterval", self.source)
        self.assertNotIn("setTimeout", self.source)


if __name__ == "__main__":
    unittest.main()
