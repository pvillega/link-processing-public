import json
from pathlib import Path
import subprocess

import pytest

ROOT=Path(__file__).resolve().parents[1]


def popup(html,*,url='https://fixture.substack.com/p/post',act=False):
    code=r'''
import fs from 'node:fs';import {parseHTML} from 'linkedom';
const {document}=parseHTML('<!doctype html><html><body>'+JSON.parse(process.argv[2])+'</body></html>');
globalThis.document=document;globalThis.location=new URL(process.argv[3]);
globalThis.innerHeight=900;globalThis.getComputedStyle=node=>({display:node.style.display||'block',visibility:node.style.visibility||'visible',position:node.style.position||'static'});
let clicks=0;
for(const node of document.querySelectorAll('*')) {node.getBoundingClientRect=()=>({top:0,bottom:800,width:800,height:800});node.click=()=>clicks++;}
const value=eval(fs.readFileSync('workers/browser_substack.js','utf8'))(JSON.parse(process.argv[4]));
console.log(JSON.stringify({value,clicks}));
'''
    process=subprocess.run(['node','--input-type=module','-',json.dumps(html),url,json.dumps(act)],input=code,text=True,capture_output=True,check=True,cwd=ROOT)
    return json.loads(process.stdout)


def prompt(control):
    return '<div role="dialog"><form><input type="email">'+control+'</form></div>'


def test_substack_single_explicit_dismissal_never_submits_email():
    html=prompt('<button type="button">No thanks</button><button type="submit">Subscribe</button>')
    assert popup(html)['value']['status']=='dismissible'
    output=popup(html,act=True)
    assert output['clicks']==1 and output['value']['status']=='clicked'
    assert output['value']['counts']=={'visible_dialogs':1,'visible_email_inputs':1,
        'visible_dismissal_controls':1,'matched_prompts':1,'eligible_controls':1}


@pytest.mark.parametrize('control',[
    '<button>No thanks</button>',
    '<button type="submit">No thanks</button>',
    '<button type="button" disabled>No thanks</button>',
    '<a href="https://evil.example.org/">Continue reading</a>',
    '<a href="/p/other">Continue reading</a>',
    '<a href="/p/post?subscribe=true">Continue reading</a>',
    '<a href="/p/post" target="_blank">Continue reading</a>',
    '<button type="button">Buy now</button>',
])
def test_invalid_or_effectful_control_is_never_clicked(control):
    output=popup(prompt(control),act=True)
    assert output['clicks']==0 and output['value']['status']=='ambiguous'


def test_multiple_controls_and_lookalike_hosts_are_rejected():
    html=prompt('<button type="button">No thanks</button><button type="button">Continue reading</button>')
    assert popup(html,act=True)['clicks']==0
    assert popup(html,url='https://substack.com.evil.example.org/p/post',act=True)['value']['status']=='not-applicable'


def test_hidden_and_unrelated_email_forms_do_not_trigger_dismissal():
    assert popup('<div style="display:none">'+prompt('<button type="button">No thanks</button>')+'</div>',act=True)['value']['status']=='not-present'
    assert popup('<form><input type="email"><button type="submit">Subscribe</button></form>',act=True)['value']['status']=='not-present'


def test_unknown_prompt_structure_is_observable_but_never_clicked():
    output=popup('<div><p>NEVER_RETURN_SOURCE</p><button type="button">No thanks</button></div>',act=True)
    assert output['clicks']==0 and output['value']['status']=='not-present'
    assert output['value']['counts']['visible_dismissal_controls']==1
    assert output['value']['counts']['matched_prompts']==0
    assert 'NEVER_RETURN_SOURCE' not in json.dumps(output)


def test_fixed_subscription_overlay_with_sibling_dismissal():
    html='<div style="position:fixed"><section><form><input type="email"><button type="submit">Subscribe</button></form><button type="button">No thanks</button></section></div>'
    output=popup(html,act=True)
    assert output['value']['status']=='clicked' and output['clicks']==1
    assert output['value']['counts']['visible_dialogs']==0
    assert output['value']['counts']['matched_prompts']==1


def test_inline_sibling_form_is_not_treated_as_a_modal():
    html='<div><form><input type="email"><button type="submit">Subscribe</button></form><button type="button">No thanks</button></div>'
    output=popup(html,act=True)
    assert output['value']['status']=='not-present' and output['clicks']==0


@pytest.mark.parametrize('wrapper',['subscription-widget-wrap','preloads'])
def test_inline_signup_wrappers_and_cookie_footer_are_not_subscription_prompts(wrapper):
    html=('<article><h1>Fixture</h1><div class="'+wrapper+'"><form>'
          '<input type="email"><button type="submit">Subscribe</button></form></div></article>'
          '<footer style="position:fixed"><button type="button">Reject</button></footer>')
    output=popup(html,act=True)
    assert output['value']['status']=='not-present' and output['clicks']==0


def test_dialog_with_only_hidden_email_is_not_a_subscription_prompt():
    output=popup('<div role="dialog"><input type="email" style="display:none">'
                 '<button type="button">Reject</button></div>',act=True)
    assert output['value']['status']=='not-present' and output['clicks']==0


@pytest.mark.parametrize('invalid', [False, True])
def test_supervisor_popup_diagnostic_exposes_only_validated_counts(tmp_path, invalid):
    from link_processing.collect.chrome_mediator import ExistingChromeMediator,BrowserSettings
    from link_processing.collect.egress import ReadGrant
    from link_processing.collect.pacing import PacingGate
    from link_processing.collect.adapters import AdapterError
    url='https://fixture.substack.com/p/post'
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),
        PacingGate(tmp_path),None,resolver=lambda _:('8.8.8.8',))
    counts={'visible_dialogs':0,'visible_email_inputs':0,'visible_dismissal_controls':1,
        'matched_prompts':0,'eligible_controls':0}
    value={'schema_version':1,'status':'not-present','counts':counts}
    if invalid: value['counts']={'page_text':'NEVER_RETURN_SOURCE'}
    mediator._operation=lambda *args,**kwargs:{'result':{'status':'readable'} if kwargs.get('stdin')==mediator.access_projection else value}
    mediator._observed_destination=lambda grant,target,platform:target
    if invalid:
        with pytest.raises(AdapterError,match='browser-projection-failed') as caught:
            mediator.describe_popup(ReadGrant(url))
        assert 'NEVER_RETURN_SOURCE' not in str(caught.value)
    else:
        observed=mediator.describe_popup(ReadGrant(url))
        assert observed=={'resolved_url':url,'popup_status':'not-present','candidate_count':0,'counts':counts,'access_status':'readable'}
