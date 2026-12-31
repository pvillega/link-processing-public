/* Installed fixed projection. Never supplied by a page/model. No input values,
 * storage, cookies, credentials, or account chrome are exposed. */
((accessOnly=false,xArticleScope=()=>null) => {
  const MAX_TEXT=16*1024*1024;
  // Keep article header/footer provenance for offline date extraction. The
  // worker removes unrelated chrome before rendering the source body.
  const excluded='nav,aside,[role=navigation],form,input,textarea,select,[contenteditable]:not([contenteditable="false"]),.comments,#comments,.comment-list,.advertisement,.ads,.recommendations';
  const unrelated='nav,aside,[role=navigation],form,.comments,#comments,.comment-list,.advertisement,.ads,.recommendations';
  let root=document.querySelector('.theme-doc-markdown,.vp-doc,[data-doc-content],article,[itemprop="articleBody"]') || document.querySelector('main,[role="main"]');
  let legacy=false,structural=false,xArticle=null;
  if(['x.com','www.x.com','twitter.com','www.twitter.com'].includes(location.hostname) &&
      (/^\/i\/articles?\/[0-9]+\/?$/.test(location.pathname) || /^\/[^/]+\/status\/[0-9]+\/?$/.test(location.pathname))) {
    xArticle=xArticleScope();
    if(!xArticle)return {schema_version:1,status:'unsupported-main-scope'};
    root=xArticle.reader;legacy=true;
  }
  let splitArticle=null;
  // Shared split-title/body templates. A unique substantive post body and
  // independent title block establish scope; hostnames supply no authority.
  if(!root) {
    const foreign=unrelated+',blockquote,[role=dialog],[aria-modal=true],[class*="CommentsList"]';
    const bodies=[...document.querySelectorAll('[class$="-postContent"],[data-article-body]')].filter(node=>!node.closest(foreign));
    const headers=[...document.querySelectorAll('[class$="-title"],[data-article-header]')].filter(node=>!node.closest(foreign));
    if(bodies.length===1 && headers.length===1 && !headers[0].contains(bodies[0])) {
      const header=headers[0],body=bodies[0];
      const titles=[...header.querySelectorAll('h1')].filter(node=>!node.closest(foreign));
      if(titles.length===1 && body.querySelector('p,ul,ol,pre,blockquote,table,figure,h2,h3')) {
        root=document.createElement('article');root.appendChild(titles[0].cloneNode(true));
        const authors=[...header.querySelectorAll('a[rel~="author"],[itemprop="author"],a[href^="/users/"]')].filter(node=>!node.closest(foreign));
        const dates=[...header.querySelectorAll('time[datetime]')].filter(node=>!node.closest(foreign+',.updated,.modified,[itemprop="dateModified"]'));
        const byline=document.createElement('div');
        if(authors.length===1)byline.appendChild(authors[0].cloneNode(true));
        if(dates.length===1)byline.appendChild(dates[0].cloneNode(true));
        if(byline.childNodes.length)root.appendChild(byline);
        root.appendChild(body.cloneNode(true));splitArticle={authors,dates,body};
      }
    }
  }
  if(!root) {
    // Fixed structural fallback for legacy single-post blog templates. Select
    // the whole post, not only its body, so its title/byline/date are retained.
    // No page-derived selector, title matching, or whole-body heuristic.
    const postSelector='.post,.hentry',bodySelector='.post-content,.entry-content';
    const posts=[...document.querySelectorAll(postSelector)].filter(node=>
      !node.closest(unrelated) && !node.parentElement?.closest(postSelector));
    if(posts.length===1) {
      const post=posts[0];
      const titles=[...post.querySelectorAll('h1')].filter(node=>!node.closest(unrelated));
      const bodies=[...post.querySelectorAll(bodySelector)].filter(node=>
        !node.closest(unrelated) && !node.parentElement?.closest(bodySelector));
      if(titles.length===1 && bodies.length===1 &&
          bodies[0].querySelector('p,ul,ol,pre,blockquote,table,figure,h2,h3')) {
        root=post;legacy=true;
      }
    }
  }
  // Generic single-article div layout: require one scope, one title and a
  // substantive body. Hostnames and URL dates supply no layout authority.
  if(!root) {
    // Older entry templates use H2 for the article and H1 for the site name.
    // Require an exact head-title match instead of accepting any section H2.
    const foreign=unrelated+',blockquote,[role=dialog],[aria-modal=true]';
    const entries=[...document.querySelectorAll('.entry')].filter(node=>
      !node.closest(foreign) && !node.parentElement?.closest('.entry'));
    if(entries.length===1) {
      const entry=entries[0];
      const headings=[...entry.querySelectorAll('h1,h2')].filter(node=>!node.closest(foreign));
      const paragraphs=[...entry.querySelectorAll('p')].filter(node=>!node.closest(unrelated));
      const normalized=text=>(text||'').replace(/\s+/g,' ').trim();
      const titles=[document.title,...[...document.querySelectorAll('head meta[property="og:title"]')].map(node=>node.getAttribute('content'))].map(normalized).filter(Boolean);
      if(headings.length===1 && headings[0].localName==='h2' &&
          titles.includes(normalized(headings[0].textContent)) && paragraphs.length>=2 &&
          !entry.querySelector('article,main,[role=main]')) {
        root=entry;legacy=true;
      }
    }
  }
  for(const scopeSelector of ['.content,.post-content,.entry-content','.container,.container-lg']) {
    if(root)break;
    const scopes=[...document.querySelectorAll(scopeSelector)].filter(node=>
      !node.closest(unrelated) && !node.parentElement?.closest(scopeSelector));
    if(scopes.length===1) {
      const scope=scopes[0];
      const headings=[...scope.querySelectorAll('h1')].filter(node=>!node.closest(unrelated));
      const paragraphs=[...scope.querySelectorAll('p')].filter(node=>!node.closest(unrelated));
      if(headings.length===1 && paragraphs.length>=2 && !scope.querySelector('article,main,[role=main]')) {
        root=scope;legacy=true;
      }
    }
  }
  if(!root) {
    // Associate a unique page title with ALL owned prose, across sibling
    // sections and image gaps. Never use a publisher hostname, source phrase,
    // guessed selector, first matching intro, or the entire document body.
    const foreign=unrelated+',footer,[role=contentinfo],[role=banner],[role=dialog],[aria-modal=true],.related-posts,[data-comments],.cookie-notice';
    const headings=[...document.querySelectorAll('h1')].filter(node=>!node.closest(foreign));
    if(headings.length===1) {
      const title=headings[0];
      const normalized=text=>(text||'').replace(/\s+/g,' ').trim();
      const heading=normalized(title.textContent);
      const titles=[document.title,...[...document.querySelectorAll('head meta[property="og:title"]')].map(node=>node.getAttribute('content'))].map(normalized);
      const bound=heading.length>=8&&titles.some(text=>text===heading||(text.startsWith(heading)&&/^[\s]*[|—–:\-]/.test(text.slice(heading.length))));
      const owned=node=>!node.closest(foreign)&&(!node.closest('header')||node.closest('header').contains(title));
      const paragraphs=[...document.querySelectorAll('p')].filter(owned);
      const prose=paragraphs.filter(node=>{
        const text=normalized(node.textContent);
        const linked=[...node.querySelectorAll('a')].reduce((total,link)=>total+normalized(link.textContent).length,0);
        return text.length>=80&&linked<text.length/2;
      });
      const blocks=[...document.querySelectorAll('p,h2,h3,h4,h5,h6,pre,blockquote,ul,ol,table,figure')].filter(owned);
      if(bound&&prose.length>=3)for(let candidate=title.parentElement;candidate&&!['body','html'].includes(candidate.localName);candidate=candidate.parentElement) {
        if(blocks.every(node=>candidate.contains(node))&&prose.every(node=>candidate.contains(node))) {
          root=candidate;legacy=true;structural=true;break;
        }
      }
    }
  }
  // Visibility is checked on the live source DOM, never on the detached
  // projection. Invisible site-wide widgets and reCAPTCHA attribution badges
  // are not evidence that article access is blocked.
  const visible=node=>{
    for(let current=node;current;current=current.parentElement) {
      if(current.hidden || current.getAttribute('aria-hidden')==='true')return false;
      const style=typeof getComputedStyle==='function'?getComputedStyle(current):current.style;
      if(style && (style.display==='none' || style.visibility==='hidden' || style.visibility==='collapse' || style.opacity==='0'))return false;
    }
    if(typeof node.getClientRects==='function' && node.getClientRects().length===0)return false;
    const rect=node.getBoundingClientRect?.();
    if(rect && (rect.width<=0 || rect.height<=0))return false;
    if(rect && typeof innerWidth==='number' && typeof innerHeight==='number' &&
        (rect.bottom<=0 || rect.right<=0 || rect.top>=innerHeight || rect.left>=innerWidth))return false;
    return true;
  };
  const scope=splitArticle?.body||root;
  const scopeText=scope?(scope.innerText||scope.textContent||''):'';
  const paragraphs=scope?[...scope.querySelectorAll('p,li,pre,blockquote,table')].filter(visible).length:0;
  const ready=!!scope && paragraphs>0 && scopeText.trim().length>=256;
  const captchaNodes=[...document.querySelectorAll('iframe[src*="captcha"],[id*="captcha"],[class*="captcha"],iframe[src*="challenges.cloudflare.com"],#challenge-form')];
  let hiddenCaptcha=0,passiveCaptcha=0,blockingCaptcha=0;
  for(const node of captchaNodes) {
    if(!visible(node)){hiddenCaptcha++;continue;}
    let passive=!!node.closest('.grecaptcha-badge');
    if(node.localName==='iframe') {
      try {
        const source=new URL(node.getAttribute('src')||'',location.href);
        if(['www.google.com','www.recaptcha.net'].includes(source.hostname) &&
            /^\/recaptcha\/(api2|enterprise)\/anchor$/.test(source.pathname) && source.searchParams.get('size')==='invisible')passive=true;
      } catch {}
    }
    if(passive)passiveCaptcha++;else blockingCaptcha++;
  }
  const challengeWords=/verify you are human|unusual traffic|access denied/i;
  const scopePhrase=challengeWords.test(scopeText.slice(0,2000));
  const overlayPhrase=[...document.querySelectorAll('[role="dialog"],[aria-modal="true"]')].some(node=>visible(node) && challengeWords.test((node.innerText||node.textContent||'').slice(0,2000)));
  const headingPhrase=[...document.querySelectorAll('body > h1,body > main > h1')].some(node=>visible(node) && challengeWords.test((node.textContent||'').slice(0,256)));
  const challenge=blockingCaptcha>0 || overlayPhrase || headingPhrase || (!ready && scopePhrase);
  if(accessOnly)return {schema_version:1,status:challenge?'bot-challenge':ready?'readable':'unverified',counts:{
    captcha_nodes:Math.min(1000,captchaNodes.length),hidden_captcha_nodes:Math.min(1000,hiddenCaptcha),
    passive_captcha_nodes:Math.min(1000,passiveCaptcha),blocking_captcha_nodes:Math.min(1000,blockingCaptcha),
    scope_paragraphs:Math.min(1000,paragraphs),scope_text_chars:Math.min(1000,scopeText.trim().length),
    scope_phrase:Number(scopePhrase),overlay_phrase:Number(overlayPhrase),heading_phrase:Number(headingPhrase),
    content_ready:Number(ready)}};
  if(challenge)return {schema_version:1,status:'bot-challenge'};
  if(!root) return {schema_version:1,status:'unsupported-main-scope'};
  const liveRoot=splitArticle?.body||root;
  const ownedVideos=[...liveRoot.querySelectorAll('video')].filter(node=>!node.closest(unrelated));
  if(ownedVideos.length>8)return {schema_version:1,status:'scope-byte-limit'};
  let cueBytes=0;
  const videos=[];
  for(const [videoIndex,video] of ownedVideos.entries()) {
    const tracks=[...video.textTracks||[]].filter(track=>['captions','subtitles'].includes(track.kind));
    if(tracks.length>8)return {schema_version:1,status:'scope-byte-limit'};
    const projected=[];
    for(const track of tracks) {
      let cues;try{cues=[...track.cues||[]];}catch{cues=[];}
      if(cues.length>10000)return {schema_version:1,status:'scope-byte-limit'};
      const segments=[];
      for(const cue of cues) {
        if(typeof cue.text!=='string'||!Number.isFinite(cue.startTime)||!Number.isFinite(cue.endTime))return {schema_version:1,status:'scope-byte-limit'};
        cueBytes+=new TextEncoder().encode(cue.text).length;
        if(cueBytes>2*1024*1024)return {schema_version:1,status:'scope-byte-limit'};
        segments.push({text:cue.text,start_seconds:cue.startTime,end_seconds:cue.endTime});
      }
      const trackNode=[...video.querySelectorAll('track')].find(node=>node.track===track);
      const loaded=trackNode?.readyState===2;
      let earliest=0;try{if(video.seekable?.length)earliest=video.seekable.start(0);}catch{}
      projected.push({kind:track.kind,label:track.label||'',language:track.language||'',complete:loaded,cues:segments,
        observation:{stable_cues_observed:false,resource_loaded:loaded,duration_seconds:Number.isFinite(video.duration)?video.duration:0,earliest_available_seconds:earliest}});
    }
    videos.push({video_index:videoIndex,tracks:projected});
  }
  let clone=root.cloneNode(true);
  if(structural) {
    clone.querySelectorAll('footer,[role=contentinfo],[role=banner],.related-posts,[data-comments],.cookie-notice').forEach(node=>node.remove());
    clone.querySelectorAll('header').forEach(node=>{if(!node.querySelector('h1'))node.remove();});
  }
  if(xArticle && xArticle.body!==root) {
    // The reader also contains account/engagement controls. Capture its exact
    // title, complete outer rich text and cover images as semantic article
    // content, preserving source order and all nested body/hidden text once.
    clone=document.createElement('article');
    const covers=[...root.querySelectorAll('[data-testid="tweetPhoto"] img')].filter(node=>!xArticle.body.contains(node));
    const parts=[{node:xArticle.title,kind:'title'},{node:xArticle.body,kind:'body'},...covers.map(node=>({node,kind:'image'}))];
    parts.sort((a,b)=>a.node.compareDocumentPosition(b.node)&4?-1:1);
    for(const {node,kind} of parts) {
      if(kind==='title') {
        const heading=document.createElement('h1');
        for(const child of node.childNodes)heading.appendChild(child.cloneNode(true));
        clone.appendChild(heading);
      } else clone.appendChild(node.cloneNode(true));
    }
  }
  if(legacy) {
    // Neutral installed scope wrapper; the exact original clone stays intact.
    // Existing isolated extraction then applies its normal fidelity guards.
    const article=document.createElement('article');article.appendChild(clone);clone=article;
  }
  clone.querySelectorAll(excluded).forEach(e=>e.remove());
  if(splitArticle)clone.querySelectorAll('[class*="CommentsList"],[class*="CommentsNode"]').forEach(e=>e.remove());
  for(const el of clone.querySelectorAll('*')) {
    for(const a of [...el.attributes]) if(a.name.startsWith('on') || ['value','srcdoc','nonce'].includes(a.name)) el.removeAttribute(a.name);
  }
  const html=clone.outerHTML;
  if(html.length>MAX_TEXT) return {schema_version:1,status:'scope-byte-limit'};
  const truncated=clone.querySelector('[data-truncated="true"],[data-testid="tweet-text-show-more-link"]');
  const documentation=location.hostname.startsWith('docs.') || /^\/(docs|documentation|manual)(\/|$)/i.test(location.pathname);
  const chapterNodes=documentation?[...document.querySelectorAll('a[rel~=next],a[rel~=prev],.pagination-nav a[href],.pager a[href],[data-doc-navigation] a[href],link[rel~=next]')]:[];
  const holder=document.createElement('div');holder.setAttribute('data-doc-navigation','');
  for(const node of chapterNodes.slice(0,64)) {
    const anchor=document.createElement('a');anchor.setAttribute('href',node.getAttribute('href')||'');anchor.textContent=node.textContent||node.getAttribute('title')||'';holder.appendChild(anchor);
  }
  // Preserve bounded source identity/date evidence for isolated extraction and
  // tool-free review. This is data; no page script is executed by the worker.
  const head=document.createElement('head');
  const title=document.createElement('title');title.textContent=document.title;head.appendChild(title);
  for(const node of [...document.querySelectorAll('head link[rel~="alternate"][type="application/rss+xml"][href]')].slice(0,2)) {
    const link=document.createElement('link');link.setAttribute('rel','alternate');link.setAttribute('type','application/rss+xml');link.setAttribute('href',node.getAttribute('href'));head.appendChild(link);
  }
  const allowedMetadata=new Set(['author','article:author','article:published_time','date','datepublished','pubdate','publishdate','publication_date','description','og:title','og:description']);
  for(const node of document.querySelectorAll('head meta')) {
    const key=node.getAttribute('name')||node.getAttribute('property')||node.getAttribute('itemprop')||'';
    if(allowedMetadata.has(key.toLowerCase()))head.appendChild(node.cloneNode(true));
  }
  if(xArticle) {
    const {author,published}=xArticle;
    // Status pages can have metadata for surrounding posts. Native article
    // pages retain their own head metadata when no better reader field exists.
    const statusArticle=/^\/[^/]+\/status\/[0-9]+\/?$/.test(location.pathname);
    for(const node of head.querySelectorAll('meta')) {
      const key=(node.getAttribute('name')||node.getAttribute('property')||node.getAttribute('itemprop')||'').toLowerCase();
      if(((statusArticle || author) && ['author','article:author'].includes(key)) ||
          ((statusArticle || published) && ['article:published_time','date','datepublished','pubdate','publishdate','publication_date'].includes(key)))node.remove();
    }
    for(const [key,value] of [['author',author],['article:published_time',published]])if(value && value.length<=256) {
      const node=document.createElement('meta');node.setAttribute('name',key);node.setAttribute('content',value);head.appendChild(node);
    }
  }
  for(const node of document.querySelectorAll('head script[type="application/ld+json"]'))head.appendChild(node.cloneNode(true));
  if(splitArticle) {
    if(splitArticle.authors.length===1) {
      const value=(splitArticle.authors[0].textContent||'').trim();
      if(value && value.length<=256) {
        const meta=document.createElement('meta');meta.setAttribute('name','author');meta.setAttribute('content',value);head.appendChild(meta);
      }
    }
    if(splitArticle.dates.length===1) {
      const value=splitArticle.dates[0].getAttribute('datetime')||'';
      if(value.length<=256) {
        const meta=document.createElement('meta');meta.setAttribute('property','article:published_time');meta.setAttribute('content',value);head.appendChild(meta);
      }
    }
  }
  if(location.hostname==='arxiv.org' && /^\/abs\/[0-9]{4}\.[0-9]{4,5}$/.test(location.pathname)) {
    try {
      const current=new URL(location.href);
      const canonicals=[...document.querySelectorAll('head link[rel="canonical"][href]')];
      const sourceTitle=[...clone.querySelectorAll('h1.title')].filter(node=>!node.closest('blockquote,aside,.comments,#comments'));
      if(canonicals.length===1 && sourceTitle.length===1) {
        const canonical=new URL(canonicals[0].getAttribute('href'),current);
        if(canonical.protocol===current.protocol && canonical.host===current.host && canonical.pathname===current.pathname && !canonical.search && !current.search && !canonical.hash) {
          const fields=[...document.querySelectorAll('head meta[name="citation_date"],head meta[name="citation_publication_date"]')];
          const normalized=[];
          for(const field of fields) {
            const raw=field.getAttribute('content')||'';
            const match=raw.match(/^([0-9]{4})[\/-]([0-9]{2})[\/-]([0-9]{2})$/);
            if(!match){normalized.push(null);continue;}
            const date=match[1]+'-'+match[2]+'-'+match[3];
            const parsed=new Date(date);
            normalized.push(Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0,10)===date?date:null);
          }
          if(fields.length && fields.length<=8 && normalized.every(Boolean) && new Set(normalized).size===1) {
            const meta=document.createElement('meta');meta.setAttribute('property','article:published_time');meta.setAttribute('content',normalized[0]);head.appendChild(meta);
            for(const field of fields) {
              const proof=document.createElement('meta');proof.setAttribute('name','description');
              proof.setAttribute('content','Original citation publication evidence: '+field.getAttribute('name')+'='+field.getAttribute('content')+'; canonical '+canonical.href);head.appendChild(proof);
            }
          }
        }
      }
    } catch {}
  }
  // A publisher canonical can bind an Article's queryless identity to this
  // same observed URL when the only query is Substack's tracking r. Keep the
  // observed URL unchanged and retain the exact structured evidence for review.
  if(location.hostname.endsWith('.substack.com')) {
    try {
      const current=new URL(location.href);
      const canonicals=[...document.querySelectorAll('head link[rel="canonical"][href]')];
      const tracking=[...current.searchParams.keys()];
      if(canonicals.length===1 && tracking.length===1 && tracking[0]==='r') {
        const canonical=new URL(canonicals[0].getAttribute('href'),current);
        if(canonical.protocol===current.protocol && canonical.host===current.host && canonical.pathname===current.pathname && !canonical.search && !canonical.hash) {
          const dates=[];const proofs=[];const types=new Set(['Article','BlogPosting','NewsArticle']);
          const scripts=[...document.querySelectorAll('script[type="application/ld+json"]')];
          if(scripts.length<=64)for(const script of scripts) {
            if(script.closest('blockquote,aside,.comments,#comments,.comment-list,.recommendations') || (script.textContent||'').length>65536)continue;
            let parsed;try{parsed=JSON.parse(script.textContent||'');}catch{continue;}
            const nodes=Array.isArray(parsed)?parsed:[parsed,...(Array.isArray(parsed?.['@graph'])?parsed['@graph']:[])];
            for(const node of nodes) {
              if(!node || !(Array.isArray(node['@type'])?node['@type'].some(type=>types.has(type)):types.has(node['@type'])))continue;
              const identity=node.url || (typeof node.mainEntityOfPage==='string'?node.mainEntityOfPage:node.mainEntityOfPage?.['@id']);
              if(typeof identity!=='string' || typeof node.datePublished!=='string' || node.datePublished.length>256)continue;
              let source;try{source=new URL(identity,current);}catch{continue;}
              if(source.href!==canonical.href)continue;
              dates.push(node.datePublished);proofs.push(script);
            }
          }
          if(dates.length && new Set(dates).size===1) {
            const meta=document.createElement('meta');meta.setAttribute('property','article:published_time');meta.setAttribute('content',dates[0]);head.appendChild(meta);
            const proof=document.createElement('meta');proof.setAttribute('name','description');proof.setAttribute('content','Publication identity evidence: canonical '+canonical.href+' matches the observed source host/path; only tracking query r differs.');head.appendChild(proof);
            for(const script of new Set(proofs))if(!script.closest('head'))head.appendChild(script.cloneNode(true));
          }
        }
      }
    } catch {}
  }
  const language=document.documentElement.getAttribute('lang')||'';
  const languageAttribute=language.length<=64 && /^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$/.test(language)?' lang="'+language+'"':'';
  const resultHTML='<!doctype html><html'+languageAttribute+'>'+head.outerHTML+'<body>'+html+holder.outerHTML+'</body></html>';
  if(new TextEncoder().encode(resultHTML).length>MAX_TEXT)return {schema_version:1,status:'scope-byte-limit'};
  return {schema_version:1,status:'captured',videos,html:resultHTML,url:location.href,complete:!truncated,end_observed:!clone.querySelector('[aria-busy="true"],[data-loading="true"]')};
})
