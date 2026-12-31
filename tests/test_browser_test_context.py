from contextlib import contextmanager
import json
import subprocess

import pytest

from link_processing.collect.adapters import AdapterError
from link_processing.collect.browser_test_context import fresh_browser_target


@pytest.mark.parametrize('failure', [None,'Target.createBrowserContext','Target.createTarget'])
def test_temporary_context_has_fixed_lifecycle_and_discards_cdp_errors(tmp_path, monkeypatch, failure):
    """Exercise the real Node helper with a local fake protocol transport."""
    recorded=tmp_path/'calls.jsonl'
    preload=tmp_path/'transport.mjs'
    preload.write_text('''
import fs from 'node:fs';
globalThis.WebSocket=class {
  listeners={};
  addEventListener(event,callback) {
    (this.listeners[event]??=[]).push(callback);
    if(event==='open')queueMicrotask(()=>callback());
  }
  send(raw) {
    const call=JSON.parse(raw);
    fs.appendFileSync(RECORD,raw+'\\n');
    const result=call.method==='Target.createBrowserContext'?{browserContextId:'TEST_CONTEXT'}:
      call.method==='Target.createTarget'?{targetId:'TEST_TARGET'}:{};
    const response=call.method===FAILURE?{id:call.id,error:{message:'NEVER_RETURN_SOURCE'}}:{id:call.id,result};
    queueMicrotask(()=>{for(const handler of this.listeners.message??[])handler({data:JSON.stringify(response)});});
  }
  close() {}
};
'''.replace('RECORD',json.dumps(str(recorded))).replace('FAILURE',json.dumps(failure)))
    original=subprocess.Popen
    def launch(argv, **kwargs):
        return original([argv[0],'--import',str(preload),*argv[1:]],**kwargs)
    monkeypatch.setattr('link_processing.collect.browser_test_context.subprocess.Popen',launch)
    if failure:
        with pytest.raises(AdapterError,match='^browser-fresh-context-unavailable$') as caught:
            with fresh_browser_target('ws://127.0.0.1:9222/devtools/browser/FIXTURE'):
                pytest.fail('Unavailable context must not permit page access')
        assert 'NEVER_RETURN_SOURCE' not in str(caught.value)
    else:
        with fresh_browser_target('ws://127.0.0.1:9222/devtools/browser/FIXTURE') as target:
            assert target=='TEST_TARGET'
    calls=[json.loads(line) for line in recorded.read_text().splitlines()]
    assert calls[0]=={'id':1,'method':'Target.createBrowserContext','params':{'disposeOnDetach':True}}
    if failure=='Target.createBrowserContext':
        assert len(calls)==1
    else:
        assert calls[1]['params']=={'url':'about:blank','browserContextId':'TEST_CONTEXT'}
        assert calls[-1]['method']=='Target.disposeBrowserContext'
        assert calls[-1]['params']=={'browserContextId':'TEST_CONTEXT'}


@pytest.mark.parametrize('invalid', [False,True])
def test_first_visit_diagnostic_binds_only_owned_target_and_disposes_on_failure(tmp_path,monkeypatch,invalid):
    from link_processing.collect.chrome_mediator import ExistingChromeMediator,BrowserSettings
    from link_processing.collect.egress import ReadGrant
    from link_processing.collect.pacing import PacingGate
    lifecycle=[];operations=[]
    @contextmanager
    def fresh(_):
        lifecycle.append('created')
        try:yield 'TEST_TARGET'
        finally:lifecycle.append('disposed')
    monkeypatch.setattr('link_processing.collect.browser_test_context.fresh_browser_target',fresh)
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),
        PacingGate(tmp_path,min_gap=.001,max_gap=.001),None,resolver=lambda _:('8.8.8.8',))
    mediator._bridge_preflight=lambda:None
    counts={'visible_dialogs':0,'visible_email_inputs':0,'visible_dismissal_controls':0,
        'matched_prompts':0,'eligible_controls':0}
    def operation(args,**kwargs):
        assert mediator.target_id=='TEST_TARGET'
        operations.append(args)
        if kwargs.get('stdin')==mediator.access_projection:return {'result':{'status':'readable'}}
        return {'result':{'status':'not-present','counts':counts if not invalid else {'text':'NEVER_RETURN_SOURCE'}}}
    mediator._operation=operation
    mediator._observed_destination=lambda grant,target,platform:target
    if invalid:
        with pytest.raises(AdapterError,match='browser-projection-failed'):
            mediator.describe_popup(ReadGrant('https://fixture.substack.com/p/post'),fresh_context=True,settle_seconds=1)
    else:
        result=mediator.describe_popup(ReadGrant('https://fixture.substack.com/p/post'),fresh_context=True,settle_seconds=1)
        assert result['fresh_context']=='disposed'
    assert lifecycle==['created','disposed']
    assert operations[0]==['tab','TEST_TARGET']
    assert operations[1]==['open','https://fixture.substack.com/p/post']
    assert operations.count(['wait','1000'])==1
    assert not any(args[:2]==['tab','new'] for args in operations)
    assert mediator.target_id is None and mediator.tab_created is False


@pytest.mark.parametrize('delay',[-1,21,True,1.5])
def test_popup_delay_rejected_before_browser_or_source_access(tmp_path,delay):
    from link_processing.collect.chrome_mediator import ExistingChromeMediator,BrowserSettings
    from link_processing.collect.egress import ReadGrant
    from link_processing.collect.pacing import PacingGate
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),
        PacingGate(tmp_path),None,resolver=lambda _:pytest.fail('No source access'))
    with pytest.raises(AdapterError,match='invalid-browser-budget'):
        mediator.describe_popup(ReadGrant('https://fixture.substack.com/p/post'),settle_seconds=delay)
