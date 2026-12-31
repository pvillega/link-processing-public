from copy import deepcopy
import pytest
from link_processing.collect.chrome_mediator import ExistingChromeMediator,BrowserSettings
from link_processing.collect.egress import ReadGrant
from link_processing.collect.pacing import PacingGate
from link_processing.collect.adapters import AdapterError
from test_extract_workers import post


def test_thread_control_collects_overlapping_continuation_once(tmp_path):
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),PacingGate(tmp_path),None,resolver=lambda _:('8.8.8.8',))
    source='https://x.com/account/status/2';target='https://x.com/account/status/3'
    initial={'data':{'root_post_id':'2','posts':[post('1',author='account'),post('2',author='account',reply='1')]},'display_observation':{'start_observed':True,'loading':False},'thread_navigation':[{'url':target,'post_id':'3','role':'continuation'}]}
    sample={'status':'captured','data':{'platform':'x','url':target,'root_post_id':'3','posts':[post('2',author='account',reply='1'),post('3',author='account',reply='2')]},'display_observation':{'post_ids':['2','3'],'boundary_observed':True,'loading':False,'start_observed':False}}
    calls=[]
    mediator._operation=lambda args,**kw:calls.append(args) or {}
    mediator._observed_destination=lambda grant,target,platform:target
    mediator._scope_observation=lambda platform:deepcopy(sample)
    merged,visits=mediator._complete_thread(initial,ReadGrant(source),ReadGrant(source).validate_target(source,redirect=False),stable=True)
    assert [p['post_id'] for p in merged['data']['posts']]==['1','2','3']
    assert visits==[target] and merged['display_observation']['start_observed']
    assert calls[0]==['open',target]
    assert merged['display_observation']['stable_endpoints']


def test_thread_control_cannot_grant_an_unrelated_author_navigation(tmp_path):
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),PacingGate(tmp_path),None,resolver=lambda _:('8.8.8.8',))
    source='https://x.com/account/status/1'
    initial={'data':{'root_post_id':'1','posts':[post('1')]},'thread_navigation':[{'url':'https://x.com/other/status/3','post_id':'3'}]}
    mediator._operation=lambda *args,**kw:pytest.fail('Unrelated navigation')
    with pytest.raises(AdapterError,match='identity-mismatch'):
        mediator._complete_thread(initial,ReadGrant(source),ReadGrant(source).validate_target(source,redirect=False))


def projection(ids, *, start=False, end=False, controls=()):
    return {'status':'captured','data':{'platform':'x','root_post_id':ids[-1],
        'url':'https://x.com/account/status/'+ids[-1],
        'posts':[post(i,author='account',reply=str(int(i)-1) if i!='1' else None) for i in ids]},
        'display_observation':{'post_ids':ids,'start_observed':start,'boundary_observed':end,'loading':False},
        'thread_navigation':list(controls)}


def mediator_for(tmp_path, sample):
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),PacingGate(tmp_path),None,resolver=lambda _:('8.8.8.8',))
    mediator._operation=lambda *args,**kw:{}
    mediator._observed_destination=lambda grant,target,platform:target
    mediator._scope_observation=lambda _:deepcopy(sample)
    return mediator


def test_backward_navigation_cannot_prove_end_of_later_posts(tmp_path):
    target='https://x.com/account/status/1'
    initial=projection(['2','3'],controls=[{'url':target,'post_id':'1'}])
    sample=projection(['1','2'],start=True,end=True)
    sample['data'].update(url=target,root_post_id='1')
    mediator=mediator_for(tmp_path,sample)
    url=initial['data']['url'];grant=ReadGrant(url)
    merged,_=mediator._complete_thread(initial,grant,grant.validate_target(url,redirect=False),stable=True)
    assert not merged['display_observation']['boundary_observed']
    assert not merged['display_observation']['stable_endpoints']


def test_unvisited_controls_and_wrong_projection_identity_cannot_complete(tmp_path):
    target='https://x.com/account/status/3'
    initial=projection(['1','2'],start=True,end=True,controls=[{'url':target,'post_id':'3'}])
    sample=projection(['2','4'],end=True)
    mediator=mediator_for(tmp_path,sample)
    grant=ReadGrant(initial['data']['url']);destination=grant.validate_target(grant.url,redirect=False)
    with pytest.raises(AdapterError,match='identity-mismatch'):
        mediator._complete_thread(initial,grant,destination,stable=True)
    mediator.actions=mediator.settings.max_actions
    merged,_=mediator._complete_thread(initial,grant,destination,stable=True)
    assert not merged['display_observation']['stable_endpoints']
    assert merged['display_observation']['loading']
