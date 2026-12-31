"""Execute the installed, bounded cookie action against synthetic DOM only."""
import json
import subprocess
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[1]


def rejection(html,act=True):
    script=r'''
import fs from 'node:fs';import {parseHTML} from 'linkedom';
globalThis.document=parseHTML('<html><body>'+JSON.parse(process.argv[2])+'</body></html>').document;
globalThis.location=new URL('https://fixture.example/article');globalThis.innerHeight=900;
globalThis.getComputedStyle=node=>({display:node.style.display||'block',visibility:node.style.visibility||'visible',position:node.style.position||'static'});
let clicks=0;
for(const node of document.querySelectorAll('*')) {node.getBoundingClientRect=()=>({width:800,height:800,top:0,bottom:800});node.click=()=>clicks++;}
const value=eval(fs.readFileSync('workers/browser_cookies.js','utf8'))(JSON.parse(process.argv[3]));
console.log(JSON.stringify({value,clicks}));
'''
    result=subprocess.run(['node','--input-type=module','-',json.dumps(html),json.dumps(act)],
        input=script,text=True,capture_output=True,check=True,timeout=10,cwd=ROOT)
    assert 'NEVER_RETURN' not in result.stdout
    return json.loads(result.stdout)


@pytest.mark.parametrize('label',['Reject','Reject all','Rechazar','Rechazar todas'])
def test_explicit_unique_reject_in_cookie_banner(label):
    html='<footer style="position:fixed">Cookies NEVER_RETURN_TEXT<button type="button">'+label+'</button></footer>'
    assert rejection(html,False)['value']['status']=='dismissible'
    output=rejection(html)
    assert output['clicks']==1 and output['value']['status']=='clicked'


@pytest.mark.parametrize('control',[
    '<span>Rechazar</span>',
    '<div><span>Rechazar</span></div>',
    '<button type="button"><span>Rechazar</span></button>',
])
def test_nonstandard_cookie_reject_label_uses_one_safe_control(control):
    output=rejection('<footer style="position:fixed">Cookies NEVER_RETURN_TEXT'+control+'</footer>')
    assert output['clicks']==1 and output['value']['status']=='clicked'


@pytest.mark.parametrize('control',[
    '<a href="https://other.example/"><span>Rechazar</span></a>',
    '<button type="submit"><span>Rechazar</span></button>',
    '<button disabled><span>Rechazar</span></button>',
    '<div aria-disabled="true"><span>Rechazar</span></div>',
    '<a href="https://other.example/"><div role="button"><span>Rechazar</span></div></a>',
])
def test_nonstandard_label_cannot_hide_effectful_or_disabled_parent(control):
    output=rejection('<div role="dialog">Cookies NEVER_RETURN_TEXT'+control+'</div>')
    assert output['clicks']==0 and output['value']['status']=='ambiguous'


@pytest.mark.parametrize('control',[
    '<button>Accept</button>','<button type="submit">Reject</button>',
    '<button form="purchase">Reject</button>','<button disabled>Reject</button>',
    '<a href="/settings">Reject</a>','<a href="https://other.example/">Reject</a>',
    '<a href="https://fixture.example/article" target="_blank">Reject</a>',
    '<a href="https://fixture.example/article" download>Reject</a>',
    '<button type="button">Reject</button><button type="button">Reject all</button>',
])
def test_ambiguous_or_effectful_cookie_controls_are_never_clicked(control):
    output=rejection('<div role="dialog">Cookies NEVER_RETURN_TEXT'+control+'</div>')
    assert output['clicks']==0 and output['value']['status']=='ambiguous'


@pytest.mark.parametrize('html',[
    '<article><p>Cookies NEVER_RETURN_TEXT</p><button>Reject</button></article>',
    '<footer>Cookies NEVER_RETURN_TEXT<button>Reject</button></footer>',
    '<div role="dialog" style="display:none">Cookies<button>Reject</button></div>',
    '<div role="dialog">NEVER_RETURN_TEXT<button>Reject</button></div>',
])
def test_content_and_unrelated_or_hidden_controls_are_not_cookie_banners(html):
    output=rejection(html)
    assert output['clicks']==0 and output['value']['status']=='not-present'


@pytest.mark.parametrize('reject',[False,True])
def test_supervisor_cookie_action_verifies_disappearance_and_never_returns_text(tmp_path,reject):
    from link_processing.collect.chrome_mediator import BrowserSettings,ExistingChromeMediator
    from link_processing.collect.egress import ReadGrant
    from link_processing.collect.pacing import PacingGate
    url='https://fixture.example/article'
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),PacingGate(tmp_path),None,resolver=lambda _:('8.8.8.8',))
    mediator._observed_destination=lambda grant,target,platform:target
    counts=dict.fromkeys(('matched_banners','eligible_controls','visible_controls','reject_labels',
        'reject_prefix_labels','disabled_controls','submit_controls','navigation_controls','fragment_links','script_links'),0)
    counts.update(matched_banners=1,eligible_controls=1,visible_controls=1,reject_labels=1,reject_prefix_labels=1)
    calls=[]
    def operation(args,**kwargs):
        script=kwargs.get('stdin');calls.append(script)
        if script==mediator.access_projection:return {'result':{'status':'readable'}}
        if script==mediator.cookie_reject:return {'result':{'schema_version':1,'status':'clicked','counts':counts}}
        if script==mediator.cookie_inspect:
            after=mediator.cookie_reject in calls
            return {'result':{'schema_version':1,'status':'not-present' if after else 'dismissible',
                'counts':dict.fromkeys(counts,0) if after else counts}}
        return {}
    mediator._operation=operation
    output=mediator.describe_cookies(ReadGrant(url),reject=reject)
    assert output['cookie_status']==('dismissed' if reject else 'dismissible')
    assert calls.count(mediator.cookie_reject)==int(reject)


@pytest.mark.parametrize('value',[
    {'schema_version':1,'status':'dismissible','counts':{'page_text':'NEVER_RETURN'}},
    {'schema_version':1,'status':'clicked','counts':{'matched_banners':True,'eligible_controls':1}},
    {'schema_version':1,'status':[],'counts':{'matched_banners':1,'eligible_controls':1}},
])
def test_supervisor_rejects_unexpected_cookie_payload_without_click_or_echo(tmp_path,value):
    from link_processing.collect.chrome_mediator import BrowserSettings,ExistingChromeMediator
    from link_processing.collect.egress import ReadGrant
    from link_processing.collect.pacing import PacingGate
    from link_processing.collect.adapters import AdapterError
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),PacingGate(tmp_path),None,resolver=lambda _:('8.8.8.8',))
    mediator._observed_destination=lambda grant,target,platform:target
    def operation(args,**kwargs):
        script=kwargs.get('stdin')
        assert script!=mediator.cookie_reject
        return {'result':{'status':'readable'} if script==mediator.access_projection else value}
    mediator._operation=operation
    with pytest.raises(AdapterError,match='browser-projection-failed') as caught:
        mediator.describe_cookies(ReadGrant('https://fixture.example/article'),reject=True)
    assert 'NEVER_RETURN' not in str(caught.value)
