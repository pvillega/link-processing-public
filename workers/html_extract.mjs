/** Offline HTML extraction. Never pass a URL to Defuddle's fetching CLI. */
import fs from 'node:fs';
import crypto from 'node:crypto';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
import {parseHTML} from 'linkedom';
import {Defuddle} from 'defuddle/node';
import {normalizePublicationDate,scopedPublicationFields} from './publication_dates.mjs';

const MAX_INPUT = 24 * 1024 * 1024;
const MAX_BLOCKS = 20000;
const MAX_TEXT = 16 * 1024 * 1024;
const SECRET_KEYS=new Set(['access_token','token','auth','authorization','api_key','apikey','key','secret','signature','sig','password','passwd','credential','code','jwt','session','sessionid']);
const safeURLText=(raw,base)=>{try{const u=new URL(raw,base);let secret=false; for(const key of u.searchParams.keys()) if(SECRET_KEYS.has(key.toLowerCase())||key.toLowerCase().startsWith('x-amz-')||key.toLowerCase().startsWith('x-goog-')){u.searchParams.set(key,'REDACTED');secret=true;} return {text:secret?u.href:raw,secret};}catch{return {text:raw,secret:false};}};
const projectionText=text=>text.replace(/https?:\/\/[^\s"'<>]+/giu,raw=>safeURLText(raw).text);
const id = () => crypto.randomUUID();
const hash = text => crypto.createHash('sha256').update(text, 'utf8').digest('hex');
const normalized = text => text.replace(/\s+/gu, ' ').trim();
const displayTime='[0-9]+:[0-5][0-9](?::[0-5][0-9])?(?:[.,][0-9]{1,3})?';
const leadingTimestamp=new RegExp('^([ \\t]*)(?:\\['+displayTime+'\\]|\\('+displayTime+'\\)|'+displayTime+')(?=[ \\t]|$)[ \\t]*','gm');
const withoutTranscriptTimestamps=text=>text.replace(leadingTimestamp,'$1');
const excluded = 'nav,header:not(article header),footer:not(article footer),aside,[role=navigation],[role=banner],.comments,#comments,.comment-list,[data-comments],.advertisement,.ad,.ads,[aria-label="advertisement"],.related-posts,.recommendations,.cookie-notice';
const active = 'script,style,iframe,object,embed,form,input,textarea,select,button,canvas';
const hiddenSelector = '[hidden],[aria-hidden="true"],[style*="display:none"],[style*="display: none"],[style*="visibility:hidden"],[style*="visibility: hidden"],template';
const stdioError = code => { process.stderr.write(code + '\n'); process.exitCode = 2; };
// Exit codes are a trusted fixed diagnostic channel. Exception messages and
// source text never select or appear in the coordinator-facing diagnostics.
class WorkerFailure extends Error {
  constructor(message, exitCode) { super(message); this.exitCode=exitCode; }
}
const phaseExits=Object.freeze({'input':40,'dom-parse':41,'scope':42,'projection':43,'conversion':44,'fidelity':45,'output':46});

function scopedConversionOnly() {
  // The selected source scope is already validated and cleaned below. Pinned
  // Defuddle 0.19.5 dispatches site/DOM extractors before contentSelector; those
  // may replace our scope and sentinel. This fresh one-request worker disables
  // that registry, retaining its normal conversion/fidelity pipeline and URL.
  // Resolve only a fixed installed dependency path, never source-selected code.
  const require=createRequire(import.meta.url);
  const entry=new URL(import.meta.resolve('defuddle/node'));
  if(entry.protocol!=='file:' || !entry.pathname.endsWith('/node.js')) throw new Error('unsupported-pinned-parser');
  const {ExtractorRegistry}=require(fileURLToPath(new URL('extractor-registry.js',entry)));
  if(!Array.isArray(ExtractorRegistry?.mappings)) throw new Error('unsupported-pinned-parser');
  // The pinned parser also removes a short dated sibling of H1 regardless of
  // the optional removal flags. Dates and bylines are part of our selected
  // scope, and that heuristic can also discard a substantive dated paragraph.
  // Disable only this content-removal heuristic in the fresh CLI worker;
  // normal sanitization, conversion, and both fidelity guards remain active.
  const metadataBlock=require(fileURLToPath(new URL('removals/metadata-block.js',entry)));
  if(typeof metadataBlock?.removeMetadataBlock!=='function') throw new Error('unsupported-pinned-parser');
  ExtractorRegistry.mappings=[];
  metadataBlock.removeMetadataBlock=()=>{};
}

export async function extract(input, markPhase=()=>{}) {
  markPhase('input');
  if (!input || typeof input !== 'object' || Array.isArray(input) || Object.keys(input).some(k=>!['schema_version','html','url','kind','observation'].includes(k)) || input.schema_version !== 1 || typeof input.html !== 'string' || Buffer.byteLength(input.html) > MAX_TEXT || typeof input.url !== 'string' || !['article','documentation','repository','podcast'].includes(input.kind)) throw new WorkerFailure('invalid-extract-input',22);
  let url;
  try { url=new URL(input.url); } catch { throw new WorkerFailure('invalid-extract-url',23); }
  if (!['http:','https:'].includes(url.protocol) || url.username || url.password) throw new WorkerFailure('invalid-extract-url',23);
  markPhase('dom-parse');
  const {document} = parseHTML(input.html);
  markPhase('scope');
  const metadata = {};
  // Only explicit publication evidence is eligible; modified/event/caption
  // dates never stand in for a source publication date.
  const publicationCandidates=[];let publicationOverflow=false;
  const publication=(value,field)=>{
    const normalized=normalizePublicationDate(value);
    if(!normalized)return;
    if(publicationCandidates.length>=32){publicationOverflow=true;return;}
    publicationCandidates.push({raw_date:value,date:normalized,field,ownership:'source'});
  };
  const blocks = [];
  const candidates = [];
  const add = (kind, text, emit=false, extra={}) => {
    if (typeof text !== 'string') throw new Error('invalid-extract-text');
    if (blocks.length >= MAX_BLOCKS) throw new WorkerFailure('scope-block-limit',24);
    if(!emit) text=projectionText(text);
    const block = {block_id:id(),kind,text,source_item_id:null,emit,sha256:hash(text),...extra};
    blocks.push(block); return block;
  };
  const sourceTitle = projectionText(document.querySelector('title')?.textContent ?? '');
  add('metadata', sourceTitle);
  for (const m of document.querySelectorAll('head meta')) {
    const key = m.getAttribute('name') || m.getAttribute('property') || m.getAttribute('itemprop') || '';
    if(!['author','article:author','article:published_time','date','datepublished','pubdate','publishdate','publication_date','description','og:title','og:description'].includes(key.toLowerCase())) continue;
    const value = m.getAttribute('content') || '';
    const safeValue=safeURLText(value,url).text;
    add('metadata', key + ': ' + safeValue);
    if (['author','article:author'].includes(key.toLowerCase()) && value) (metadata.authors ??= []).push(safeValue);
    if (['article:published_time','date','datepublished','pubdate','publishdate','publication_date'].includes(key.toLowerCase()) && value) publication(value,'head-meta-publication');
  }
  const safeStructured=value=>{if(typeof value==='string') return safeURLText(value,url).text; if(Array.isArray(value)) return value.map(safeStructured); if(value&&typeof value==='object') return Object.fromEntries(Object.entries(value).map(([k,v])=>[k,safeStructured(v)])); return value;};
  // Only source identity/provenance from head metadata is in scope. Site-wide
  // state, navigation and recommendation graphs are not article content.
  const sourceSchemaTypes=new Set(['Article','BlogPosting','NewsArticle','TechArticle','PodcastEpisode']);
  for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
    if(s.closest('blockquote,[data-testid="quoteTweet"],aside,.comments,#comments,.comment-list,.recommendations'))continue;
    try {
      const value=JSON.parse(s.textContent||'');
      const nodes=Array.isArray(value)?value:[value,...(Array.isArray(value?.['@graph'])?value['@graph']:[])];
      for(const node of nodes) {
        if(!node || !(Array.isArray(node['@type'])?node['@type'].some(type=>sourceSchemaTypes.has(type)):sourceSchemaTypes.has(node['@type'])))continue;
        // A recommendation Article in the graph cannot supply this source's date.
        const identity=node.url || (typeof node.mainEntityOfPage==='string'?node.mainEntityOfPage:node.mainEntityOfPage?.['@id']);
        // Body-embedded structured data needs explicit source identity. A bare
        // Article node in a widget cannot supply the enclosing source date.
        if(!s.closest('head') && !identity)continue;
        if(identity) {try {if(new URL(identity,url).href.split('#')[0]!==url.href.split('#')[0])continue;}catch{continue;}}
        else if(nodes.filter(n=>n && (Array.isArray(n['@type'])?n['@type'].some(type=>sourceSchemaTypes.has(type)):sourceSchemaTypes.has(n['@type']))).length!==1)continue;
        const provenance=Object.fromEntries(['@type','name','headline','author','datePublished','dateModified','url','inLanguage'].filter(key=>key in node).map(key=>[key,safeStructured(node[key])]));
        add('metadata',JSON.stringify(provenance));
        publication(node.datePublished,'jsonld-publication');
      }
    } catch {}
  }
  let outputKind=input.kind;
  const schemaTexts=[...document.querySelectorAll('script[type="application/ld+json"]')].map(e=>e.textContent||'');
  const podcastMarked=input.kind==='podcast' || schemaTexts.some(text=>/"@type"\s*:\s*"PodcastEpisode"/.test(text)) || !!document.querySelector('[itemtype$="PodcastEpisode"]');
  let scope;
  if(podcastMarked) {
    outputKind='podcast-transcript';
    scope=document.querySelector('[itemprop="transcript"],#transcript,.transcript,[data-transcript]');
    metadata.transcript_source_url=input.url;
    // Discovery data only: the supervisor grants bounded RSS reads separately.
    metadata.podcast_feed_urls=[];
    for(const link of document.querySelectorAll('head link[rel~="alternate"][type="application/rss+xml"][href]')) {
      if(metadata.podcast_feed_urls.length>=2)break;
      try {
        const candidate=new URL(link.getAttribute('href'),url);
        if(!['http:','https:'].includes(candidate.protocol) || candidate.username || candidate.password)continue;
        const safe=safeURLText(candidate.href,url);if(safe.secret)continue;
        if(!metadata.podcast_feed_urls.includes(candidate.href)) {
          metadata.podcast_feed_urls.push(candidate.href);add('url',candidate.href);
        }
      } catch {}
    }
    const podcastName=document.querySelector('[itemprop="partOfSeries"] [itemprop="name"]')?.textContent;
    if(podcastName) metadata.podcast_name=podcastName;
  }
  else if (input.kind === 'repository') scope = document.querySelector('#readme article, #readme .markdown-body, article.markdown-body, [data-testid="readme"]');
  else if(input.kind==='documentation') scope=document.querySelector('.theme-doc-markdown,.vp-doc,[data-doc-content],main article,main .markdown') || document.querySelector('article,[itemprop="articleBody"]') || document.querySelector('main,[role="main"]');
  else scope = document.querySelector('article,[itemprop="articleBody"]') || document.querySelector('main,[role="main"]');
  if(!scope && !podcastMarked && input.kind==='article') {
    // Match the browser's legacy entry rule without publisher-specific logic.
    // H2 is an article title only when the source head independently binds it.
    const foreign='nav,aside,[role=navigation],form,.comments,#comments,.comment-list,.advertisement,.ads,.recommendations,blockquote,[role=dialog],[aria-modal=true]';
    const entries=[...document.querySelectorAll('.entry')].filter(node=>
      !node.closest(foreign) && !node.parentElement?.closest('.entry'));
    if(entries.length===1) {
      const entry=entries[0];
      const headings=[...entry.querySelectorAll('h1,h2')].filter(node=>!node.closest(foreign));
      const paragraphs=[...entry.querySelectorAll('p')].filter(node=>!node.closest(foreign));
      const titles=[document.title,...[...document.querySelectorAll('head meta[property="og:title"]')].map(node=>node.getAttribute('content'))].map(text=>normalized(text||'')).filter(Boolean);
      if(headings.length===1 && headings[0].localName==='h2' &&
          titles.includes(normalized(headings[0].textContent)) && paragraphs.length>=2 &&
          !entry.querySelector('article,main,[role=main]')) {
        scope=document.createElement('article');scope.appendChild(entry.cloneNode(true));
        const language=entry.closest('[lang]')?.getAttribute('lang');
        if(language && language.length<=64)scope.setAttribute('lang',language);
      }
    }
  }
  if(!scope && !podcastMarked && input.kind==='article') {
    const outside='nav,aside,[role=navigation],.comments,#comments,.comment-list,.recommendations';
    const posts=[...document.querySelectorAll('.post,.hentry,.content')].filter(node=>
      !node.closest(outside) && !node.parentElement?.closest('.post,.hentry,.content'));
    if(posts.length===1) {
      const candidate=posts[0];
      const titles=[...candidate.querySelectorAll('h1')].filter(node=>!node.closest(outside));
      const paragraphs=[...candidate.querySelectorAll('p')].filter(node=>!node.closest(outside));
      if(titles.length===1 && paragraphs.length>=2 && !candidate.querySelector('article,main,[role=main]')) {
        // Match browser projection: a neutral article wrapper keeps this
        // post's header/footer while the normal cleaner removes site chrome.
        scope=document.createElement('article');scope.appendChild(candidate.cloneNode(true));
        const language=candidate.closest('[lang]')?.getAttribute('lang');
        if(language && language.length<=64)scope.setAttribute('lang',language);
      }
    }
  }
  if(scope) {
    const scoped=scopedPublicationFields(scope);
    publicationOverflow ||= scoped.overflow;
    for(const candidate of scoped.candidates) {
      add('metadata',JSON.stringify(candidate));
      if(publicationCandidates.length>=32){publicationOverflow=true;break;}
      publicationCandidates.push(candidate);
    }
  }
  // Retain day precision when that is all the source provides. Contradictory
  // evidence leaves publication absent instead of choosing a plausible date.
  const publicationDays=new Set(publicationCandidates.map(value=>value.date.slice(0,10)));
  if(publicationDays.size===1 && !publicationOverflow) {
    metadata.published_at=publicationCandidates[0].date;
    metadata.publication_evidence={schema_version:1,source_url:url.href,source_kind:outputKind,
      selected_date:metadata.published_at,conflict:false,candidates:publicationCandidates};
  }
  // Only source-owned embed elements grant same-document acquisitions. Ordinary
  // links (including citations to PDFs) do not enter this registry.
  metadata.embedded_objects=[];
  if(scope) {
    const imageURLs=new Set();
    const ownedVideos=Array.from(scope.querySelectorAll('video')).filter(node=>!node.closest('nav,aside,.comments,#comments,.comment-list,.ads,.recommendations'));
    const addEmbed=(kind,raw,extra={})=>{
      try {
        const safe=safeURLText(raw,url);if(safe.secret)return;
        const target=new URL(raw,url);if(!['http:','https:'].includes(target.protocol)||target.username||target.password)return;
        // Discovery is bounded by worker bytes/blocks/time, not the later
        // attachment download budget. Preserve every source occurrence in the
        // DOM so distinct alt/title evidence still passes the review walk.
        if(kind==='image' && imageURLs.has(target.href))return;
        metadata.embedded_objects.push({kind,url:target.href,...extra});
        if(kind==='image')imageURLs.add(target.href);
      } catch(error) {if(error instanceof WorkerFailure)throw error;}
    };
    for(const node of scope.querySelectorAll('img[src]')) {
      if(node.closest('nav,aside,.comments,#comments,.comment-list,.ads,.recommendations,[data-testid="User-Name"]'))continue;
      const raw=node.getAttribute('src');
      if(raw && !raw.startsWith('data:'))addEmbed('image',raw,{caption:node.getAttribute('alt')||''});
    }
    for(const node of scope.querySelectorAll('object[data],embed[src],iframe[src],video track[src]')) {
      if(node.closest('nav,aside,.comments,#comments,.comment-list,.ads,.recommendations'))continue;
      const raw=node.getAttribute('data')||node.getAttribute('src')||'';
      if(node.localName==='track') {
        if(['subtitles','captions'].includes(node.getAttribute('kind')))addEmbed('caption',raw,{language:node.getAttribute('srclang')||'',video_index:ownedVideos.indexOf(node.closest('video'))});
        continue;
      }
      let target;try{target=new URL(raw,url);}catch{continue;}
      if(/\.(?:pdf|pptx)$/i.test(target.pathname) || ['application/pdf','application/vnd.openxmlformats-officedocument.presentationml.presentation'].includes(node.getAttribute('type')))addEmbed('document',raw);
      else if(['www.youtube.com','youtube.com','www.youtube-nocookie.com'].includes(target.hostname)) {
        const id=target.pathname.match(/^\/embed\/([A-Za-z0-9_-]{11})$/)?.[1];
        if(id)addEmbed('youtube','https://www.youtube.com/watch?v='+id);
      } else metadata.embedded_objects.push({kind:'unsupported-object'});
    }
    const videoCount=scope.querySelectorAll('video').length;
    for(const [videoIndex,video] of ownedVideos.entries())if(!video.querySelector('track[src]'))metadata.embedded_objects.push({kind:'unsupported-video',native:true,video_index:videoIndex});
    if(videoCount)metadata.embedded_video_count=videoCount;
  }
  const limitations=[];
  const documentation=input.kind==='documentation';
  const chapterLinks=documentation?[...document.querySelectorAll('a[rel~=next],a[rel~=prev],.pagination-nav a[href],.pager a[href],[data-doc-navigation] a[href],link[rel~=next]')]:[];
  const chapterSeen=new Set();
  for(const link of chapterLinks) {
    const raw=link.getAttribute('href'); if(!raw)continue;
    const safe=safeURLText(raw,url); const block=add('url',safe.text);
    try {
      const target=new URL(raw,url); target.hash='';
      if(!['http:','https:'].includes(target.protocol)||target.username||target.password||safe.secret||chapterSeen.has(target.href))continue;
      chapterSeen.add(target.href);
      const label=link.textContent||link.getAttribute('title')||'';
      add('link-label',label);
      candidates.push({candidate_id:id(),url:target.href,raw_url:safe.text,block_id:block.block_id,label,context:'Documentation chapter link: '+label,eligible:true,purpose:'document'});
    } catch {}
  }
  const pageLinks=documentation?[]:[...document.querySelectorAll('link[rel~=next],a[rel~=next]')].map(e=>e.getAttribute('href')).filter(Boolean);
  const paginationCandidates=[];
  for(const raw of pageLinks) {
    const block=add('url',raw);
    try {const next=new URL(raw,url); if(['http:','https:'].includes(next.protocol)) paginationCandidates.push({candidate_id:id(),url:next.href,block_id:block.block_id,purpose:'same-document-page'});} catch {}
  }
  if(paginationCandidates.length) limitations.push('pagination-incomplete');
  if (!scope) {
    if(podcastMarked) return {schema_version:1,kind:'podcast-transcript',title:sourceTitle,body_markdown:'',blocks,candidates,metadata,complete:false,capture_limitations:['transcript-unavailable'],completeness_evidence:{scope_selected:false}};
    if (input.kind === 'repository') {
      const name = document.querySelector('[itemprop="name"]')?.textContent ?? sourceTitle;
      const description = document.querySelector('[itemprop="about"], [data-testid="repository-description"]')?.textContent ?? '';
      add('body', [name,description].filter(Boolean).join('\n\n'), true);
      return {schema_version:1,kind:'repository',title:name,body_markdown:[name,description].filter(Boolean).join('\n\n'),blocks,candidates,metadata:{project_name:name,project_description:description},complete:input.observation?.response_complete===true&&input.observation?.end_observed===true,capture_limitations:['missing-readme'],completeness_evidence:{response_complete:input.observation?.response_complete===true,scope_selected:false,body_preserved:true,end_observed:false,observed_blocks:blocks.length}};
    }
    return {schema_version:1,kind:'article',title:sourceTitle,body_markdown:'',blocks,candidates,metadata,complete:false,capture_limitations:['unsupported-main-scope'],completeness_evidence:{scope_selected:false}};
  }
  scope = scope.cloneNode(true);
  scope.querySelectorAll(excluded).forEach(e => e.remove());
  markPhase('projection');
  // Only hidden/comment metadata from included substantive scope enters review.
  const walk = node => {
    if (node.nodeType === 8) add('comment', node.textContent || '');
    if (node.nodeType === 1) {
      for (const attribute of node.attributes) {
        if (attribute.name.startsWith('on') || ['title','aria-label','alt','data-content','data-description'].includes(attribute.name)) add('attribute', attribute.name + ': ' + safeURLText(attribute.value,url).text);
      }
    }
    for (const child of node.childNodes) walk(child);
  };
  walk(scope);
  for (const element of scope.querySelectorAll(hiddenSelector)) {
    if(!element.parentElement?.closest(hiddenSelector)) add('hidden', element.textContent || '');
  }
  for (const element of scope.querySelectorAll('script,style')) {
    if(!element.closest(hiddenSelector)) add('hidden', element.textContent || '');
  }
  scope.querySelectorAll(hiddenSelector+','+active).forEach(e => e.remove());
  // Strip comments, handlers and active URLs before emitting inert Markdown.
  const strip = node => {
    for (const child of [...node.childNodes]) {
      if (child.nodeType === 8) child.remove();
      else {
        if (child.nodeType === 1) {
          for (const a of [...child.attributes]) if (a.name.startsWith('on') || ['srcdoc','style'].includes(a.name)) child.removeAttribute(a.name);
          if (child.hasAttribute('href')) {
            const raw=child.getAttribute('href');
            const safe=safeURLText(raw,url);
            const context=normalized(child.parentElement?.textContent || child.textContent || '');
            const block=add('url', safe.text);
            let destination=null;
            try { const dest=new URL(raw, url); if (['http:','https:'].includes(dest.protocol) && !dest.username && !dest.password && !safe.secret) destination=dest.href; } catch {}
            const candidate={candidate_id:id(),url:destination,raw_url:safe.text,block_id:block.block_id,label:child.textContent||'',context,eligible:destination!==null,purpose:'document'};
            candidates.push(candidate);
            if (destination) child.setAttribute('href', destination); else child.removeAttribute('href');
          }
          for(const assetKey of ['srcset','data-src','data-srcset','poster']) if(child.hasAttribute(assetKey)){add('url',safeURLText(child.getAttribute(assetKey),url).text);child.removeAttribute(assetKey);}
          if (child.hasAttribute('src')) {
            // Images are candidate attachments, never automatic browser requests.
            add('url', safeURLText(child.getAttribute('src'),url).text);
            child.removeAttribute('src');
          }
        }
        strip(child);
      }
    }
  };
  strip(scope);
  // Asset URLs and link candidates are already retained above. After removing
  // image sources, an anchor without visible text becomes an empty Markdown
  // link. The pinned converter deletes that link together with surrounding
  // newlines, which can join a closing code fence to the next source paragraph.
  // Drop only the empty anchor's href; preserve its children, text and evidence.
  for(const link of scope.querySelectorAll('a[href]')) {
    if(!normalized(link.textContent || '')) link.removeAttribute('href');
  }
  if(podcastMarked) {
    // Retain every changed original node for source screening. Fidelity below
    // checks the deterministic text projection, not the omitted timing labels.
    const boundaries=new Set(['p','div','li','h1','h2','h3','h4','h5','h6','pre','blockquote','tr','td','section','article']);
    const removeTiming=(node,lineStart=true)=>{
      const boundary=node.nodeType===1&&boundaries.has(node.localName);
      if(boundary) lineStart=true;
      if(node.nodeType===1&&node.localName==='br') return true;
      if(node.nodeType===3) {
        const original=node.textContent||'';
        // A new inline element does not begin a transcript line. Prefix with
        // an inert character when speech precedes it, retaining inline times.
        const prefix=lineStart?'':'x';
        const text=withoutTranscriptTimestamps(prefix+original).slice(prefix.length);
        if(text!==original) {add('caption',original);node.textContent=text;}
        const newline=original.lastIndexOf('\n');
        if(newline>=0) lineStart=!/\S/u.test(original.slice(newline+1));
        else if(/\S/u.test(original)) lineStart=false;
      }
      for(const child of node.childNodes) lineStart=removeTiming(child,lineStart);
      return boundary?true:lineStart;
    };
    removeTiming(scope);
  }
  const before = normalized(scope.textContent || '');
  const significantUnits = [...scope.querySelectorAll('h1,h2,h3,h4,h5,h6,p,li,pre,table,blockquote')].filter(e => !e.parentElement?.closest('pre,table,blockquote'));
  const sourceUnits = significantUnits.map(e => ({kind:e.localName,text:normalized(e.textContent || '')}));
  scope.id='lp-scope';
  const cleanDocument = parseHTML('<!doctype html><html><head><title></title></head><body></body></html>').document;
  cleanDocument.querySelector('title').textContent=sourceTitle;
  cleanDocument.body.appendChild(scope);
  // Defuddle drops a leading H1 as a title. A fixed non-source sentinel keeps
  // the first source heading in place; its exact Markdown prefix is removed.
  const sentinel='LPEXTRACTORSENTINEL'+id().replaceAll('-','');
  const sentinelNode=cleanDocument.createElement('p'); sentinelNode.textContent=sentinel;
  scope.insertBefore(sentinelNode,scope.firstChild);
  // Defuddle is deliberately prevented from fetching even if a future adapter
  // attempts an asynchronous extractor. The OS worker has no network as well.
  const denyFetch=async()=>{throw new Error('offline-fetch-denied');};
  globalThis.fetch=denyFetch;
  markPhase('conversion');
  const result=await Defuddle(cleanDocument,input.url,{useAsync:false,fetch:denyFetch,includeReplies:false,contentSelector:'#lp-scope',markdown:false,separateMarkdown:true,removeExactSelectors:false,removePartialSelectors:false,removeLowScoring:false,removeContentPatterns:false,removeHiddenElements:false,removeSmallImages:false,standardize:false,debug:false});
  markPhase('fidelity');
  const renderedDocument=parseHTML('<html><body>'+result.content+'</body></html>').document;
  const renderedScope=renderedDocument.querySelector('#lp-scope') || renderedDocument.body;
  const renderedSentinel=renderedScope.querySelector('p');
  if(renderedSentinel?.textContent===sentinel) renderedSentinel.remove(); else throw new WorkerFailure('sentinel-mismatch',25);
  const after=normalized(renderedScope.textContent || '');
  // The pinned converter catches Markdown errors and returns an HTML fallback.
  // Distinguish that operational failure from a changed prefix, without exposing
  // its exception, fallback HTML or console output outside the isolated worker.
  if(result.contentMarkdown?.startsWith('Partial conversion completed with errors. Original HTML:\n\n')) throw new WorkerFailure('markdown-conversion-failed',29);
  if(!result.contentMarkdown?.startsWith(sentinel)) throw new WorkerFailure('markdown-sentinel-mismatch',28);
  // Defuddle removes empty links together with surrounding blank lines. After
  // a leading linked logo loses its unfetched image, that cleanup can join our
  // marker directly to the first source heading. Require the exact full marker
  // in both representations; its artificial separator is optional. Remove no
  // source characters. Full ordered text/structure checks below still apply.
  const markdown=result.contentMarkdown.slice(sentinel.length).replace(/^\n\n/u,'');
  if(projectionText(markdown)!==markdown) throw new WorkerFailure('source-secret-url',26);
  add('body',markdown,true);
  // Fidelity compares every source unit here; the reviewed Markdown contains
  // those words once. Hash/count evidence does not duplicate the whole article.
  const renderedUnits=[...renderedScope.querySelectorAll('h1,h2,h3,h4,h5,h6,p,li,pre,table,blockquote')].filter(e=>!e.parentElement?.closest('pre,table,blockquote')).map(e=>({kind:e.localName,text:normalized(e.textContent||'')}));
  const structurePreserved=JSON.stringify(sourceUnits)===JSON.stringify(renderedUnits);
  const textPreserved=before.replace(/\s/gu,'')===after.replace(/\s/gu,'');
  const bodyPreserved=structurePreserved && textPreserved;
  if (!bodyPreserved) limitations.push('fidelity-mismatch');
  const obs=input.observation || {};
  if(typeof obs!=='object'||Array.isArray(obs)||Object.keys(obs).some(k=>!['response_complete','expected_pages','observed_pages','end_observed'].includes(k))) throw new WorkerFailure('invalid-observation',27);
  const responseComplete=obs.response_complete===true;
  const pagesComplete=Number.isSafeInteger(obs.expected_pages) && Number.isSafeInteger(obs.observed_pages) && obs.expected_pages===obs.observed_pages && obs.observed_pages>0;
  const endObserved=obs.end_observed===true;
  if (!responseComplete) limitations.push('incomplete-response');
  if (!pagesComplete) limitations.push('pagination-unverified');
  if (!endObserved) limitations.push('end-unverified');
  if (!before || !markdown) limitations.push('empty-scope');
  if (input.kind==='repository') {
    metadata.project_name=document.querySelector('[itemprop="name"]')?.textContent || sourceTitle;
    metadata.project_description=document.querySelector('[itemprop="about"], [data-testid="repository-description"]')?.textContent || '';
    metadata.source_tags=[...document.querySelectorAll('a.topic-tag,[data-testid="topic-tag"]')].map(e=>e.textContent || '');
    for(const v of [metadata.project_name,metadata.project_description,...metadata.source_tags]) add('metadata',v);
  }
  return {schema_version:1,kind:outputKind,title:sourceTitle || result.title || '',body_markdown:markdown,blocks,candidates,metadata,complete:limitations.length===0,capture_limitations:limitations,completeness_evidence:{response_complete:responseComplete,expected_pages:obs.expected_pages ?? null,observed_pages:obs.observed_pages ?? null,end_observed:endObserved,scope_selected:true,body_preserved:bodyPreserved,text_preserved:textPreserved,structure_preserved:structurePreserved,source_text_sha256:hash(before),rendered_text_sha256:hash(after),source_unit_count:sourceUnits.length,ordered_block_ids:blocks.map(b=>b.block_id)},source_sha256:hash(input.html),pagination_candidates:paginationCandidates,transform_version:podcastMarked?'defuddle-0.19.5-offline-scoped-transcript-text-v5':'defuddle-0.19.5-offline-scoped-v4'};
}

if (process.argv[1] && import.meta.url === new URL('file:'+process.argv[1]).href) {
  let phase='input';
  try {
    const inputPath=process.argv[2] || '/input/data', outputPath=process.argv[3] || '/output/result.json';
    const data=fs.readFileSync(inputPath);
    if(data.byteLength>MAX_INPUT) throw new WorkerFailure('input-size-limit',20);
    // Python launcher validates duplicate keys on protocol inputs; HTML remains data.
    let input;
    try { input=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(data)); }
    catch { throw new WorkerFailure('invalid-input-json',21); }
    // This side effect is confined to the fresh CLI worker. Importing extract
    // into a developer harness must not modify other users of the dependency.
    scopedConversionOnly();
    const result=await extract(input, value=>{phase=value;});
    phase='output';
    fs.writeFileSync(outputPath,JSON.stringify(result),{encoding:'utf8',flag:'w',mode:0o600});
  } catch (error) {
    stdioError('extract-failed');
    process.exitCode=error instanceof WorkerFailure ? error.exitCode : phaseExits[phase];
  }
}
