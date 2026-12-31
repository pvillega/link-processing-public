"""Publisher-independent date discovery through both HTTP and Chrome HTML."""
import json
import subprocess

import pytest

from link_processing.collect.publication_dates import normalize_publication_date
from link_processing.contracts import Capture
from link_processing.operations.publication_dates import publication_capsule
from test_extract_workers import run_node
from test_publication_dates import _project_article_html


@pytest.mark.parametrize('browser',[False,True])
@pytest.mark.parametrize('field',[
    '<header><p class="date">12 May 2026</p></header>',
    '<footer><p class="date">12 May 2026</p></footer>',
    '<footer><p>Originally published: May 12, 2026</p></footer>',
    '<footer>Published: May 12, 2026</footer>',
    '<div class="byline"><time datetime="2026-05-12">12 May 2026</time></div>',
    '<p class="post-date">Tuesday, 12 May 2026 6:05 UTC</p>',
    '<p>Publication date: May 12, 2026</p>',
])
def test_article_owned_dates_are_shared_across_capture_routes(tmp_path,browser,field):
    html='<html><body><article><h1>Exact title</h1><p>Exact first words.</p><h2>Section</h2><p>Exact ending.</p>'+field+'</article></body></html>'
    if browser:
        html=_project_article_html(html,'https://brand-new-blog.example/post')['html']
    output=run_node(tmp_path,html)
    assert output['metadata']['published_at'].startswith('2026-05-12')
    assert 'Exact first words.' in output['body_markdown'] and 'Exact ending.' in output['body_markdown']
    capture=Capture('c','r','https://example.org/article','https://example.org/article','',
        '','article',metadata=output['metadata'],complete=True)
    capsule,date=publication_capsule(capture)
    assert date.startswith('2026-05-12')
    assert any('12 May 2026' in block['text'] or 'May 12, 2026' in block['text'] for block in output['blocks'])


@pytest.mark.parametrize('container',['article','main','div class="content"'])
def test_browser_retains_owned_footer_date_before_content_cleanup(tmp_path,container):
    closing=container.split()[0]
    html='<html><body><'+container+'><h1>Exact title</h1><p>First original paragraph.</p><p>Last original paragraph.</p><footer><p>Published: 12 May 2026</p></footer></'+closing+'></body></html>'
    projected=_project_article_html(html,'https://new-site.example/no-date-path')
    output=run_node(tmp_path,projected['html'])
    assert output['metadata']['published_at']=='2026-05-12'


@pytest.mark.parametrize('field',[
    '<footer><p>Copyright 2026</p></footer>',
    '<footer><p class="date">Updated May 12, 2026</p></footer>',
    '<footer><p>Last updated <time datetime="2026-05-12">May 12, 2026</time></p></footer>',
    '<footer><time itemprop="dateModified" datetime="2026-05-12">May 12, 2026</time></footer>',
    '<footer><p class="last-updated"><time datetime="2026-05-12">May 12, 2026</time></p></footer>',
    '<header><time class="event-date" datetime="2026-05-12">May 12, 2026</time></header>',
    '<blockquote><footer><p>Published: May 12, 2026</p></footer></blockquote>',
    '<aside><p class="published">May 12, 2026</p></aside>',
    '<section itemscope itemtype="https://schema.org/Event"><time itemprop="datePublished" datetime="2026-05-12">May 12, 2026</time></section>',
    '<div class="comments"><p>Published May 12, 2026</p></div>',
    '<footer><p class="date">Tuesday, 13 May 2026 6:05 UTC</p></footer>',
    '<footer><p class="date">31 February 2026</p></footer>',
    '<p class="date">10/06/2026</p>',
])
def test_nonpublication_and_ambiguous_fields_stay_undated(tmp_path,field):
    html='<html><body><article><h1>Exact title</h1><p>Exact original words.</p>'+field+'</article></body></html>'
    assert 'published_at' not in run_node(tmp_path,html)['metadata']


def test_unrelated_page_footer_cannot_date_article(tmp_path):
    html='<html><body><article><h1>Exact title</h1><p>Exact original words.</p></article><footer><p>Published: May 12, 2026</p></footer></body></html>'
    assert 'published_at' not in run_node(tmp_path,html)['metadata']


def test_conflicting_header_and_footer_dates_remain_absent(tmp_path):
    html='<html><body><article><h1>Exact title</h1><header><p class="date">May 12, 2026</p></header><p>Exact original words.</p><footer><p>Published: May 13, 2026</p></footer></article></body></html>'
    assert 'published_at' not in run_node(tmp_path,html)['metadata']


@pytest.mark.parametrize('language,expected',[
    ('da','2026-06-10'),('en-GB','2026-06-10'),('en-US','2026-10-06'),('',None),('en',None),
])
def test_numeric_order_comes_from_page_language_not_hostname(tmp_path,language,expected):
    html='<html lang="'+language+'"><body><article><h1>Exact title</h1><header><span class="article-date">10.06.2026</span></header><p>Exact original words.</p></article></body></html>'
    projected=_project_article_html(html,'https://arbitrary.example/post')
    output=run_node(tmp_path,projected['html'])
    assert output['metadata'].get('published_at')==expected
    if expected:
        capture=Capture('c','r','https://example.org/article','https://example.org/article','',
            '','article',metadata=output['metadata'],complete=True)
        assert publication_capsule(capture)[1]==expected


@pytest.mark.parametrize('raw,language,expected',[
    ('Monday, 12 October 2026 6:05 UTC','','2026-10-12T06:05:00Z'),
    ('Tuesday, 12 October 2026 6:05 UTC','',None),
    ('Posted on May 12, 2026','','2026-05-12'),
    ('Published: 31/12/2026','','2026-12-31'),
    ('10.06.2026','da','2026-06-10'),
    ('10.06.2026','en-US','2026-10-06'),
    ('10.06.2026','',None),
    ('2026-05-12 6:05 UTC','','2026-05-12T06:05:00Z'),
    ('Monday, 31 February 2026','',None),
])
def test_worker_and_receipt_normalizers_agree(raw,language,expected):
    script="import {normalizePublicationDate} from './workers/publication_dates.mjs';console.log(JSON.stringify(normalizePublicationDate("+json.dumps(raw)+","+json.dumps(language)+")));"
    output=json.loads(subprocess.run(['node','--input-type=module','-'],input=script,text=True,capture_output=True,check=True).stdout)
    normalized=normalize_publication_date(raw,language)
    assert normalized==expected
    assert normalize_publication_date(output)==expected


def test_generic_div_article_works_over_http_without_browser_wrapping(tmp_path):
    html='<html lang="en-GB"><body><div class="content"><header><h1>Exact title</h1><p>Exact byline.</p></header><p>Exact first words.</p><p>Exact final words.</p><footer><p class="date">Published: 12/05/2026</p></footer></div></body></html>'
    output=run_node(tmp_path,html)
    assert output['complete'] and output['metadata']['published_at']=='2026-05-12'
    assert 'Exact first words.' in output['body_markdown'] and 'Exact final words.' in output['body_markdown']
    assert '# Exact title' in output['body_markdown'] and 'Exact byline.' in output['body_markdown']
