"""The picker must not download a whole library to populate a control."""
import unittest

from test_reference_upload_batches import PREAMBLE
from test_web_modal_runtime import SETUP as MODAL_SETUP
from test_web_studio_generate_image_operation_controls import run_studio_module_script

# The native dialog's real focus/layout is verified by Chromium. This fixture
# uses the shared modal runtime model, with DOM reparenting for the gallery.
PICKER_SETUP = MODAL_SETUP + r"""
window.location={origin:'https://gateway.example'};
const turn=()=>new Promise(resolve=>setImmediate(resolve));
const append=Node.prototype.appendChild;
Node.prototype.appendChild=function(node){
  if(node.parent)node.parent.children=node.parent.children.filter(child=>child!==node);
  return append.call(this,node);
};
"""


class StudioReferencePagingTest(unittest.TestCase):
    def test_lazy_pages_retry_preserves_last_page_and_stale_search_cannot_replace_it(self):
        script = PICKER_SETUP + """
        const {createReferencePicker} = await import('./studio/features/generate-image/reference-picker.js');
        let fail = true, pending, latestSignal;
        const requests = [];
        const load = async ({query, offset, signal}) => {
          requests.push([query,offset]); latestSignal=signal;
          if (query === 'slow') return new Promise(resolve => {pending = resolve;});
          if (offset === 80 && fail) {fail=false; throw Error('busy');}
          return {items:[{value:'/uploads/img'+offset+'.png',label:'Page row '+offset}],total:10000};
        };
        const picker = createReferencePicker({name:'ref', load});
        const root=picker.field('References');document.body.append(root);
        const label=node=>node.children?.[0]?.textContent;
        const clickLabel=word=>{
          const node=walk(document.body,n=>n.tagName==='button' && (n.textContent===word || label(n)===word))[0];
          assert.ok(node, word); assert.ok(!node.disabled); node.listeners.click();
        };
        const { t } = await import('./studio/i18n.js');
        const action=key=>clickLabel(t('picker.'+key));
        const hasRow=n=>walk(document.body,node=>node.textContent==='Page row '+n).length>0;
        assert.equal(requests.length,0);
        action('open'); await turn(); assert.ok(hasRow(0));
        action('next'); await turn(); assert.ok(hasRow(40));
        action('next'); await turn(); assert.ok(hasRow(40));
        action('retry'); await turn(); assert.ok(hasRow(80));
        const query=walk(document.body,n=>n.type==='search')[0]; query.value='slow';action('search');await turn();
        const signal=latestSignal; picker.close(); assert.ok(signal.aborted);
        pending({items:[],total:0});await turn();
        assert.ok(hasRow(80));assert.equal(walk(document.body,n=>n.tagName==='dialog').length,0);assert.equal(document.body.style.overflow,'clip');assert.deepEqual(requests,[['',0],['',40],['',80],['',80],['slow',0]]);
        console.log(JSON.stringify({ok:true}));
        """
        self.assertTrue(run_studio_module_script(script, {})["ok"])

    def test_upload_display_name_is_a_label_not_a_media_locator(self):
        script = PREAMBLE + """
        const {assetDisplayName, buildAssetDownloadName} = await import('./studio/lib/asset-url.js');
        const {imageReferenceAssets} = await import('./studio/features/generate-image/reference-assets.js');
        const asset = {id:'asset1', source:'upload', media_type:'image', display_name:'catalog-cover-513.png',
          filename:'upload_11111111111111111111111111111111.png', url_path:'/uploads/opaque.png'};
        assert.equal(assetDisplayName(asset), 'catalog-cover-513.png');
        assert.equal(buildAssetDownloadName(asset), 'angemedia-catalog-cover-513.png');
        const [picked] = imageReferenceAssets([asset]);
        assert.equal(picked.label, assetDisplayName(asset));
        assert.equal(picked.value, '/uploads/opaque.png');
        console.log(JSON.stringify({ok:true}));
        """
        self.assertTrue(run_studio_module_script(script, {})["ok"])

    def test_thumbnail_is_bounded_and_original_preview_requires_disclosure_and_raster_local_path(self):
        script = PICKER_SETUP + """
        const {createReferencePicker} = await import('./studio/features/generate-image/reference-picker.js');
        const {imageReferenceAssets} = await import('./studio/features/generate-image/reference-assets.js');
        const data=[
          {id:'unique', media_type:'image',source:'upload',filename:'folder/示例.png',url_path:'/uploads/safe.png'},
          {id:'external',media_type:'image',url_path:'https://outside.invalid/image.png'},
          {id:'svg',media_type:'image',url_path:'/uploads/vector.svg'},
        ];
        const items=imageReferenceAssets(data);
        assert.equal(items.length,1);assert.equal(items[0].label,'示例.png');
        const unsafe=[...items,{label:'External',value:'https://outside.invalid/other.png'}];
        const root=createReferencePicker({name:'ref',load:async()=>({items:unsafe,total:2})}).field('References');
        document.body.append(root);
        walk(root,n=>n.tagName==='button')[0].listeners.click();await turn();
        const all=(node,tag)=>walk(node,n=>n.tagName===tag);
        const thumbs=all(document.body,'img');assert.equal(thumbs.length,1);
        assert.equal(thumbs[0].src,'/v1/admin/media/uploads/safe.png?thumbnail=true');
        const buttons=walk(document.body,n=>n.tagName==='button' && hasClass(n,'reference-preview-action'));
        assert.equal(buttons.length,1);buttons[0].listeners.click();
        const dialogs=all(document.body,'dialog');assert.equal(dialogs.length,2);
        const img=all(dialogs[1],'img')[0];
        assert.equal(img.src,'/v1/admin/media/uploads/safe.png');assert.equal(img.alt,'示例.png');
        dialogs[1].listeners.cancel({preventDefault(){}});
        assert.equal(all(document.body,'dialog').length,1);
        assert.equal(all(document.body,'img').length,1);assert.ok(all(document.body,'img')[0].src.endsWith('?thumbnail=true'));
        dialogs[0].listeners.cancel({preventDefault(){}});
        assert.equal(all(document.body,'dialog').length,0);assert.equal(document.body.style.overflow,'clip');
        console.log(JSON.stringify({ok:true}));
        """
        self.assertTrue(run_studio_module_script(script, {})["ok"])
