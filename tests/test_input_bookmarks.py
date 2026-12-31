import base64
import json
from pathlib import Path
import subprocess
import sys
import pytest
from link_processing.input.bookmarks import BookmarkError, BookmarkLimits, parse_bookmarks, normalize_bookmark_input
from link_processing.input.normalize import RootObservation, normalize_observations
from link_processing.input.routing import ScopeCoverage, resolve_route


def test_netscape_only_primary_bookmarks_and_duplicate_observations():
    source=b'''<!DOCTYPE NETSCAPE-Bookmark-file-1><HTML><DL><p><DT><H3>Folder https://example.org/not-root</H3><DL><p><DT><A HREF="https://example.org/article?utm_source=fixture">Original title</A><DD>verbatim note<DT><A HREF="https://example.org/article">Second observation</A></DL><DT><A HREF="https://example.org/other">Other</A></DL></HTML>'''
    roots=normalize_bookmark_input(source,format='netscape-html')
    assert roots['observation_count']==3
    assert len(roots['roots'])==2
    first=roots['roots'][0]
    assert first['reference_depth']==0 and first['root_entitlement']
    assert [o['title'] for o in first['observations']]==['Original title','Second observation']
    assert first['observations'][0]['note']=='verbatim note'
    assert first['observations'][0]['folders']==('Folder https://example.org/not-root',)


def test_chromium_not_arbitrary_url_strings():
    document={'roots':{'bookmark_bar':{'type':'folder','name':'Folder','children':[{'type':'url','name':'title https://example.org/inert','url':'https://example.org/primary','other_url':'https://example.org/inert'}]}},'extra':'https://example.org/inert'}
    rows=parse_bookmarks(json.dumps(document).encode(),format='chromium-json')
    assert [r.url for r in rows]==['https://example.org/primary']


def test_export_does_not_self_promote_reference_inventories():
    export={'schema_version':1,'format':'link-processing-primary-urls','entries':[{'source_url':'https://example.org/root','visited_urls':['https://example.org/inert'],'root_groups':[{'reference_url':'https://example.org/inert2'}]}]}
    assert [r.url for r in parse_bookmarks(json.dumps(export).encode(),format='archive-export-json')]==['https://example.org/root']


@pytest.mark.parametrize('data,format',[(b'{"schema_version":1,"schema_version":1,"bookmarks":[]}','bookmarks-json'),(b'{"schema_version":1,"bookmarks":[],"anything":"https://example.org"}','bookmarks-json'),(b'<html><a href="https://example.org">A</a></html>','netscape-html'),(b'{"type":"unsupported"}','firefox-json')])
def test_unsupported_malformed_and_duplicate_keys_fail(data,format):
    with pytest.raises(BookmarkError): parse_bookmarks(data,format=format)


def test_bounded_tree_rejects_instead_of_truncating():
    data=json.dumps({'schema_version':1,'bookmarks':[{'url':'https://example.org/a'},{'url':'https://example.org/b'}]}).encode()
    with pytest.raises(BookmarkError,match='input-item-limit'): parse_bookmarks(data,format='bookmarks-json',limits=BookmarkLimits(max_items=1))
    with pytest.raises(BookmarkError,match='input-depth-limit'): parse_bookmarks(b'['*40+b']'*40,format='bookmarks-json')


def test_conflicting_intent_preserves_both_notes_and_needs_choice():
    roots=normalize_observations([RootObservation(0,'https://example.org',note='first',intent='content'),RootObservation(1,'https://example.org/',note='second',intent='interest')])
    assert len(roots)==1 and roots[0].conflicting_intent
    assert [o.note for o in roots[0].observations]==['first','second']


def test_sampled_classifier_cannot_discard_unseen_tail():
    result={'route':'interest','confidence':'high','resource_class':'app','evidence_block_ids':['first'],'capsule_digest':'a'*64}
    assert resolve_route('auto',result,ScopeCoverage(('first','tail'),('first',),True,'a'*64))=='needs-route'
    assert resolve_route('auto',result,ScopeCoverage(('first','tail'),('first','tail'),True,'a'*64))=='interest'
    result['resource_class']='article'
    assert resolve_route('auto',result,ScopeCoverage(('first','tail'),('first','tail'),True,'a'*64))=='needs-route'
    assert resolve_route('content',result,ScopeCoverage((),(),False,'a'*64))=='content'


def test_real_input_worker_protocol(tmp_path):
    input_file=tmp_path/'input'; output=tmp_path/'result.json'; output.touch()
    input_file.write_text(json.dumps({'format':'bookmarks-json','data_base64':base64.b64encode(b'{"schema_version":1,"bookmarks":[{"url":"https://example.org/root"}]}').decode()}))
    result=subprocess.run([sys.executable,'workers/bookmarks.py',str(input_file),str(output)],capture_output=True)
    assert result.returncode==0 and not result.stdout
    private=json.loads(output.read_text())
    assert private['roots'][0]['canonical_url']=='https://example.org/root'
