"""公共弹窗的提交、关闭与滚动所有权合同；原生交互另用浏览器验收。"""
import unittest

from test_web_studio_generate_image_operation_controls import run_studio_module_script
from test_web_studio_provider_channels import DOM

SETUP = DOM + r"""
const mark=(node,value)=>{node.isConnected=value;node.children.forEach(n=>mark(n,value));};
Node.prototype.appendChild=function(node){this.children.push(node);node.parent=this;mark(node,!!this.isConnected);return node;};
Node.prototype.append=function(...nodes){nodes.forEach(n=>this.appendChild(n));};
Node.prototype.remove=function(){this.parent.children=this.parent.children.filter(n=>n!==this);mark(this,false);};
Node.prototype.querySelectorAll=function(selector){return walk(this,n=>selector.split(',').includes(n.tagName));};
Node.prototype.querySelector=function(selector){return this.querySelectorAll(selector)[0];};
Node.prototype.focus=function(){document.activeElement=this;};
Node.prototype.showModal=function(){this.open=true;};
Node.prototype.close=function(){this.open=false;};
Node.prototype.removeAttribute=function(name){delete this[name];};
document.body=new Node('body');document.body.style={overflow:'clip'};document.body.isConnected=true;
const trigger=new Node('button');document.body.append(trigger);trigger.focus();
const listeners=new Map();globalThis.window={
 addEventListener(name,fn){if(!listeners.has(name))listeners.set(name,new Set());listeners.get(name).add(fn);},
 removeEventListener(name,fn){listeners.get(name)?.delete(fn);}
};
const {confirmModal,doubleConfirmModal,lockModalScroll}=await import('./studio/components/modal.js');
const {setLanguage}=await import('./studio/i18n.js');setLanguage('en-US');
const controls=overlay=>walk(overlay,n=>n.tagName==='button');
const options={title:'Fixture',message:'Fixture only',confirmLabel:'Proceed',cancelLabel:'Cancel'};
"""


class ModalRuntimeTest(unittest.TestCase):
    def run_case(self, script):
        self.assertTrue(run_studio_module_script(SETUP + script + "\nconsole.log(JSON.stringify({ok:true}));", {})['ok'])

    def test_scroll_ownership_is_idempotent_and_independent_of_close_order(self):
        self.run_case(r"""
const first=lockModalScroll(),second=lockModalScroll();first();first();
assert.equal(document.body.style.overflow,'hidden');second();assert.equal(document.body.style.overflow,'clip');
""")

    def test_confirmation_allows_only_one_pending_callback(self):
        self.run_case(r"""
let release,calls=0;
const overlay=confirmModal({...options,onConfirm:()=>{calls++;return new Promise(resolve=>{release=resolve;});}});
const [cancel,confirm]=controls(overlay);
const pending=confirm.listeners.click();await confirm.listeners.click();
assert.equal(calls,1);assert.equal(confirm.disabled,true);assert.equal(cancel.textContent,'Close');
release();await pending;assert.equal(overlay.isConnected,false);assert.equal(document.body.style.overflow,'clip');
assert.equal(document.activeElement,trigger);
""")

    def test_failed_callback_stays_open_and_never_retries_without_a_click(self):
        self.run_case(r"""
let calls=0;
const overlay=confirmModal({...options,onConfirm:async()=>{calls++;if(calls===1)throw new Error('private details');}});
const confirm=controls(overlay)[1];await confirm.listeners.click();
assert.equal(calls,1);assert.equal(overlay.isConnected,true);assert.equal(confirm.disabled,false);
const error=walk(overlay,n=>n.role==='alert')[0];assert.equal(error.hidden,false);assert.ok(!error.textContent.includes('private details'));
await confirm.listeners.click();assert.equal(calls,2);assert.equal(overlay.isConnected,false);
""")

    def test_double_confirmation_keeps_phrase_requirement_and_busy_guard(self):
        self.run_case(r"""
let release,calls=0;
const overlay=doubleConfirmModal({...options,secondMessage:'Second stage',confirmText:'CLEAN',onConfirm:()=>{calls++;return new Promise(resolve=>{release=resolve;});}});
controls(overlay)[1].listeners.click();
const typed=overlay.querySelector('input'),confirm=controls(overlay)[1];
typed.value='wrong';typed.listeners.input();await confirm.listeners.click();assert.equal(calls,0);
typed.value=' CLEAN ';typed.listeners.input();const pending=confirm.listeners.click();
typed.value='CLEAN';typed.listeners.input();assert.equal(confirm.disabled,true);await confirm.listeners.click();assert.equal(calls,1);
release();await pending;assert.equal(overlay.isConnected,false);
""")

    def test_server_preview_waits_for_response_and_submits_exact_preview_once(self):
        self.run_case(r"""
let releasePreview,releaseConfirm,previews=0,confirmed=0,revoked=0;
const token={fixture:'immutable preview'};
const overlay=doubleConfirmModal({...options,secondMessage:'Second stage',confirmText:'CLEAN',
 loadPreview:()=>{previews++;return new Promise(resolve=>{releasePreview=resolve;});},
 revokePreview:()=>{revoked++;},
 onConfirm:({preview})=>{assert.equal(preview,token);confirmed++;return new Promise(resolve=>{releaseConfirm=resolve;});}
});
const next=controls(overlay)[1];const pendingPreview=next.listeners.click();
await next.listeners.click();assert.equal(previews,1);assert.equal(confirmed,0);
assert.equal(overlay.querySelector('input'),undefined);assert.equal(next.disabled,true);
releasePreview(token);await pendingPreview;
await next.listeners.click();assert.equal(previews,1);
const typed=overlay.querySelector('input'),confirm=controls(overlay)[1];
typed.value='wrong';typed.listeners.input();await confirm.listeners.click();assert.equal(confirmed,0);
typed.value='CLEAN';typed.listeners.input();const pendingConfirm=confirm.listeners.click();
await confirm.listeners.click();assert.equal(confirmed,1);assert.equal(confirm.disabled,true);
releaseConfirm();await pendingConfirm;assert.equal(overlay.isConnected,false);assert.equal(revoked,0);
""")

    def test_closing_pending_preview_revokes_returned_ticket_without_confirmation(self):
        self.run_case(r"""
let release,confirmed=0;const revoked=[];
const token={fixture:'late preview'};
const overlay=doubleConfirmModal({...options,secondMessage:'Second stage',confirmText:'CLEAN',
 loadPreview:()=>new Promise(resolve=>{release=resolve;}),
 revokePreview:preview=>{revoked.push(preview);},
 onConfirm:()=>{confirmed++;}
});
const [cancel,next]=controls(overlay);const pending=next.listeners.click();
cancel.listeners.click();assert.equal(overlay.isConnected,false);
release(token);await pending;
assert.deepEqual(revoked,[token]);assert.equal(confirmed,0);assert.equal(overlay.querySelector('input'),undefined);
""")

    def test_route_close_invalidates_pending_callback_without_reopening(self):
        self.run_case(r"""
let release,active;
const overlay=confirmModal({...options,onConfirm:async({isActive})=>{await new Promise(resolve=>{release=resolve;});active=isActive();}});
const pending=controls(overlay)[1].listeners.click();
[...listeners.get('hashchange')].forEach(fn=>fn());
assert.equal(overlay.isConnected,false);release();await pending;assert.equal(active,false);
assert.equal(document.body.style.overflow,'clip');assert.equal(listeners.get('hashchange').size,0);
""")


    def test_rejected_ticket_cannot_be_reused_after_fresh_preview(self):
        self.run_case(r"""
Node.prototype.disabled=false; // Native HTMLButtonElement exposes a boolean property.
let issued=0, sent=[], revoked=[];
const overlay=doubleConfirmModal({...options, secondMessage:'Review',confirmText:'CLEAN',previewLabel:'Preview',
 loadPreview:async()=>({id:++issued}), revokePreview:p=>revoked.push(p.id),
 canPreviewAgain:e=>e.safe?.code==='cleanup_scope_changed',
 onConfirm:async({preview})=>{sent.push(preview.id);throw {safe:{code:'cleanup_scope_changed',message:'Review a new preview.'}};}
});
await controls(overlay)[1].listeners.click();
const oldInput=overlay.querySelector('input'),oldButton=controls(overlay)[1];
oldInput.value='CLEAN';await oldButton.listeners.click();
assert.equal(overlay.querySelector('input'),undefined);assert.equal(controls(overlay)[1].textContent,'Preview');
assert.deepEqual(revoked,[1]);assert.deepEqual(sent,[1]);assert.equal(issued,1);
await controls(overlay)[1].listeners.click();
const freshInput=overlay.querySelector('input'),freshButton=controls(overlay)[1];
assert.equal(issued,2);assert.equal(freshInput.value,'');assert.equal(freshButton.disabled,true);
oldInput.value='CLEAN';await oldButton.listeners.click();await freshButton.listeners.click();
assert.deepEqual(sent,[1]);freshInput.value='CLEAN';await freshButton.listeners.click();assert.deepEqual(sent,[1,2]);
""")

    def test_ambiguous_or_closed_submission_neither_replays_nor_revokes(self):
        self.run_case(r"""
for (const dismiss of [false,true]) {
 let reject,confirmed=0,revoked=0,issued=0;
 const overlay=doubleConfirmModal({...options,secondMessage:'Review',confirmText:'CLEAN',loadPreview:async()=>({id:++issued}),
  revokePreview:()=>revoked++,canPreviewAgain:()=>false,
  onConfirm:()=>{confirmed++;return new Promise((_,r)=>{reject=r;});}
 });
 await controls(overlay)[1].listeners.click();const typed=overlay.querySelector('input'),[cancel,submit]=controls(overlay);
 typed.value='CLEAN';const pending=submit.listeners.click();await submit.listeners.click();
 if(dismiss)cancel.listeners.click();reject(new Error('private transport detail'));await pending;
 if(!dismiss){
   assert.equal(overlay.querySelector('input'),undefined);assert.equal(controls(overlay).length,1);
   assert.equal(controls(overlay)[0].textContent,'Close');
   assert.ok(!walk(overlay,n=>n.role==='alert')[0].textContent.includes('private transport detail'));
   await submit.listeners.click();controls(overlay)[0].listeners.click();
 }
 assert.equal(confirmed,1);assert.equal(revoked,0);assert.equal(issued,1);assert.equal(overlay.isConnected,false);
}
""")
