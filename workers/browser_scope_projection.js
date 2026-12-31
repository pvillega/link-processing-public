/* Fixed social/transcript projection, no source-selected JS or selectors. */
(() => {
  const limit=10000, textLimit=16*1024*1024;
  const host=location.hostname.toLowerCase();
  const privateVideoPlaylists=[],privateVideoIdentities=[];
  let mediaResourceNames=null;
  const hiddenSelector='[hidden],[aria-hidden="true"],template';
  const hidden=root=>Array.from(root.querySelectorAll(hiddenSelector)).filter(e=>{
    // An included hidden ancestor's textContent already covers every nested
    // descendant, including ordinary children. Retain each DOM location once;
    // identical text in independent roots remains separate evidence. Ancestors
    // outside the selected root cannot suppress this root's source evidence.
    const ancestor=e.parentElement?.closest(hiddenSelector);
    return !ancestor || ancestor===root || !root.contains(ancestor);
  }).map(e=>e.textContent||'').filter(Boolean);
  const anchorsOf=root=>Array.from(root.querySelectorAll('a[href]'));
  const refs=root=>Array.from(root.querySelectorAll('a[href]')).filter(a=>!a.closest('nav,aside,header,footer,[data-testid="User-Name"]')).map(a=>{
    // Displayed expanded destinations are still untrusted URL evidence. The
    // supervisor validates them; a shortened link never widens redirect grants.
    const expanded=a.getAttribute('data-expanded-url')||a.getAttribute('title')||'';
    let target=a.href;
    try {const url=new URL(expanded);if(url.protocol==='https:'&&!url.username&&!url.password)target=url.href;} catch {}
    return {url:target,label:a.textContent||'',category:'substantive'};
  });
  const observedPlaylists=(video,videoIndex,postId,quoted)=>{
    const thumbnailIdentity=raw=>{
      try {
        const url=new URL(raw,location.href);
        if(url.protocol!=='https:' || url.host!=='pbs.twimg.com' || url.username || url.password)return null;
        const match=url.pathname.match(/^\/(ext_tw_video_thumb|amplify_video_thumb)\/([0-9]{1,30})\//);
        return match?{kind:match[1].replace('_thumb',''),id:match[2]}:null;
      } catch {return null;}
    };
    let identity=thumbnailIdentity(video.poster||'');let association='poster';
    if(!identity) {
      const player=video.closest?.('[data-testid="videoPlayer"]');
      if(!player || quoted?.contains?.(player))return [];
      const identities=Array.from(player.querySelectorAll('img')).map(image=>thumbnailIdentity(image.currentSrc||image.getAttribute('src')||'')).filter(Boolean);
      const unique=Array.from(new Map(identities.map(item=>[item.kind+'/'+item.id,item])).values());
      if(unique.length!==1)return [];
      identity=unique[0];association='player-thumbnail';
    }
    privateVideoIdentities.push({post_id:postId,video_index:videoIndex,media_kind:identity.kind,media_id:identity.id,association});
    if(mediaResourceNames===null) {
      try {
        // Observe names only, never network bodies, request headers or cookies.
        mediaResourceNames=typeof performance==='undefined'?[]:performance.getEntriesByType('resource').slice(-2048).map(entry=>entry.name).filter(name=>typeof name==='string'&&name.length<=8192);
      } catch {mediaResourceNames=[];}
    }
    const names=[{url:video.currentSrc||'',observation:'current-src'},...mediaResourceNames.map(url=>({url,observation:'resource-timing'}))];
    const matches=[];const seen=new Set();
    for(const entry of names) {
      if(entry.url.length>8192)continue;
      let url;try{url=new URL(entry.url,location.href);}catch{continue;}
      if(url.protocol!=='https:' || url.host!=='video.twimg.com' || url.username || url.password)continue;
      const match=url.pathname.match(/^\/(ext_tw_video|amplify_video)\/([0-9]{1,30})\/(?:[A-Za-z0-9_.-]+\/)*[A-Za-z0-9_.-]+\.m3u8$/);
      if(!match || match[1]!==identity.kind || match[2]!==identity.id || seen.has(url.href))continue;
      seen.add(url.href);
      matches.push({post_id:postId,video_index:videoIndex,media_kind:identity.kind,media_id:identity.id,url:url.href,association,observation:entry.observation});
      if(matches.length===8)break;
    }
    return matches;
  };
  const captionVideos=(root,quoted,postId)=>{
    const videos=Array.from(root.querySelectorAll('video')).filter(video=>!quoted || !quoted.contains(video));
    if(videos.length>8)return null;
    let cueBytes=0;
    const output=[];
    for(const [videoIndex,video] of videos.entries()) {
      const tracks=Array.from(video.textTracks||[]).filter(track=>['captions','subtitles'].includes(track.kind));
      if(tracks.length>8)return null;
      const projected=[];
      for(const track of tracks) {
        let cues;try{const observed=track.cues;if(observed && observed.length>10000)return null;cues=Array.from(observed||[]);}catch{cues=[];}
        if(cues.length>10000)return null;
        const segments=[];
        for(const cue of cues) {
          if(typeof cue.text!=='string' || !Number.isFinite(cue.startTime) || !Number.isFinite(cue.endTime))return null;
          const text=cue.text;const size=new TextEncoder().encode(text).length;
          cueBytes+=size;if(size>65536 || cueBytes>2*1024*1024)return null;
          segments.push({text,start_seconds:cue.startTime,end_seconds:cue.endTime});
        }
        if(new TextEncoder().encode(track.label||'').length>4096 || new TextEncoder().encode(track.language||'').length>256)return null;
        const trackNode=Array.from(video.querySelectorAll('track')).find(node=>node.track===track);
        const resourceLoaded=trackNode?.readyState===2;
        let earliest=0;try{if(video.seekable?.length)earliest=video.seekable.start(0);}catch{}
        const duration=Number.isFinite(video.duration)?video.duration:0;
        projected.push({kind:track.kind,label:track.label||'',language:track.language||'',complete:resourceLoaded,cues:segments,observation:{stable_cues_observed:false,resource_loaded:resourceLoaded,duration_seconds:duration,earliest_available_seconds:earliest}});
      }
      privateVideoPlaylists.push(...observedPlaylists(video,videoIndex,postId,quoted));
      if(privateVideoPlaylists.length>64 || privateVideoIdentities.length>64)return null;
      output.push({video_index:videoIndex,tracks:projected});
    }
    return output;
  };
  if(['x.com','www.x.com','twitter.com','www.twitter.com'].includes(host)) {
    const storyMatch=location.pathname.match(/^\/i\/trending\/(\d+)$/);
    if(storyMatch) {
      const primary=document.querySelector('[data-testid="primaryColumn"]');
      if(!primary)return {schema_version:1,status:'story-summary-unavailable'};
      const tablist=primary.querySelector('[role="tablist"]') || primary.querySelector('nav');
      const navigation=tablist?.closest?.('nav') || primary.querySelector('nav');
      const topTab=tablist && Array.from(tablist.querySelectorAll('[role="tab"]')).find(tab=>
        (tab.getAttribute('aria-label') || tab.textContent || '').trim()==='Top');
      if(!topTab || topTab.getAttribute('aria-selected')!=='true') return {schema_version:1,status:'story-top-scope-unverified'};
      const region=primary.querySelector('section[role="region"]');
      let summaryRoot=primary.querySelector('[data-testid="storySummary"], [data-testid="trendDescription"]');
      let titleRoot=primary.querySelector('[data-testid="storyTitle"], [data-testid="trendTitle"]');
      let noticeRoot=null,publishedAt='';
      if(!summaryRoot && region && navigation) {
        const regionTitle=region.querySelector(':scope > h1');
        let prior=navigation.previousElementSibling;
        for(let i=0;prior && i<3;i++,prior=prior.previousElementSibling) {
          const parts=Array.from(prior.children||[]);
          if(prior.localName!=='div' || parts.length!==4 || prior.querySelector('article,nav,form'))continue;
          const time=parts[1].querySelector('time');
          const headerTitle=parts[0].querySelector('span');
          const summarySpan=parts[2].querySelector('div > span');
          if(!regionTitle || !time || !headerTitle || !summarySpan)continue;
          if((headerTitle.textContent||'').trim()!==(regionTitle.textContent||'').trim())continue;
          titleRoot=headerTitle;summaryRoot=parts[2];noticeRoot=parts[3];publishedAt=time.getAttribute('datetime')||'';break;
        }
      }
      if(!summaryRoot) return {schema_version:1,status:'story-summary-unavailable'};
      const topPosts=[]; const seen=new Set();
      // A story Top timeline is not a post reply timeline. Read only identities
      // here: each selected post body is captured/reviewed in its own document.
      const timeline=region||primary;
      for(const element of timeline.querySelectorAll('article[data-testid="tweet"], h2')) {
        if(element.localName==='h2')break;
        const permalink=Array.from(element.querySelectorAll('a[href]')).find(a=>
          a.querySelector('time') && /^\/[^/]+\/status\/\d+(?:\/[^/]*)*$/.test(a.pathname));
        const match=permalink?.pathname.match(/^\/([^/]+)\/status\/(\d+)/);
        if(!match || seen.has(match[2])) continue;
        seen.add(match[2]);
        topPosts.push({post_id:match[2],author_id:match[1],url:new URL('/'+match[1]+'/status/'+match[2],permalink.href).href,rank:topPosts.length+1});
        if(topPosts.length===4) break;
      }
      const summary=summaryRoot.innerText||summaryRoot.textContent||'';
      if(!summary.trim()) return {schema_version:1,status:'story-summary-unavailable'};
      if(summary.length>textLimit) return {schema_version:1,status:'scope-byte-limit'};
      const summaryExpanded=!summaryRoot.querySelector('[data-testid="tweet-text-show-more-link"], [aria-expanded="false"]');
      const loading=!!primary.querySelector('[role="progressbar"], [aria-busy="true"]');
      const viewportAtEnd=window.scrollY+window.innerHeight>=document.documentElement.scrollHeight-4;
      const selectionComplete=topPosts.length===4 || topPosts.length>=3 && viewportAtEnd && !loading;
      return {schema_version:1,status:'captured',mode:'scope',display_observation:{post_ids:topPosts.map(p=>p.post_id),loading,viewport_at_end:viewportAtEnd},data:{platform:'x-story',url:location.href,title:titleRoot?.innerText||titleRoot?.textContent||document.title,story_id:storyMatch[1],summary,source_notice:noticeRoot?.innerText||noticeRoot?.textContent||'',published_at:publishedAt,top_posts:topPosts,references:refs(summaryRoot),hidden:hidden(summaryRoot),observation:{response_complete:document.readyState!=='loading',summary_expanded:summaryExpanded,top_tab_verified:true,selection_complete:selectionComplete,selection_limit:4,observed_posts:topPosts.length}}};
    }
    const rootMatch=location.pathname.match(/^\/[^/]+\/status\/(\d+)/);
    if(!rootMatch) return {schema_version:1,status:'unsupported-platform-scope'};
    const posts=[]; const quoteURLs={}; const identities=[];
    for(const element of document.querySelectorAll('article[data-testid="tweet"]')) {
      const anchors=Array.from(element.querySelectorAll('a[href]'));
      const permalink=anchors.find(a=>a.querySelector('time') && /\/status\/\d+/.test(a.pathname));
      if(!permalink) continue;
      const match=permalink.pathname.match(/^\/([^/]+)\/status\/(\d+)/); if(!match) continue;
      identities.push({element,permalink,match});
    }
    const rootIndex=identities.findIndex(item=>item.match[2]===rootMatch[1]);
    if(rootIndex<0) return {schema_version:1,status:'unsupported-platform-scope'};
    const parentId=item=>{
      const value=item.element.getAttribute?.('data-reply-to-id')||item.element.getAttribute?.('data-in-reply-to-status-id');
      if(/^[0-9]+$/.test(value||''))return value;
      const link=item.element.querySelector('a[rel="in-reply-to"][href],a[data-testid="reply-parent"][href]');
      return link?.pathname.match(/^\/[^/]+\/status\/([0-9]+)/)?.[1]||null;
    };
    const selected=[identities[rootIndex]]; let boundary=false,ambiguous=false;
    const author=selected[0].match[1].toLowerCase();
    // Build only explicit same-author edges. Inspect identities before bodies.
    for(let i=rootIndex-1;i>=0;i--) {
      const item=identities[i];
      if(item.match[1].toLowerCase()!==author || parentId(selected[0])!==item.match[2])break;
      selected.unshift(item);
    }
    for(const item of identities.slice(rootIndex+1)) {
      if(item.match[1].toLowerCase()!==author){boundary=true;break;}
      if(parentId(item)!==selected.at(-1).match[2]){ambiguous=true;break;}
      selected.push(item);
    }
    const threadNavigation=[];
    const firstParent=parentId(selected[0]);
    if(firstParent && !selected.some(item=>item.match[2]===firstParent)) {
      // An explicit parent ID still needs a source-observed author permalink.
      const links=[...selected[0].element.querySelectorAll('a[href]')];
      const link=links.find(link=>link.pathname.match(/^\/([^/]+)\/status\/([0-9]+)/)?.slice(1).join('/')===selected[0].match[1]+'/'+firstParent);
      if(link)threadNavigation.push({url:link.href,post_id:firstParent,role:'ancestor'});
    }
    for(const item of selected)for(const link of item.element.querySelectorAll('a[href]')) {
      const target=link.pathname.match(/^\/([^/]+)\/status\/([0-9]+)\/?$/);
      if(target && target[1].toLowerCase()===author && !selected.some(item=>item.match[2]===target[2]) &&
         /^(?:show this thread|show thread|continue thread)$/i.test((link.textContent||'').trim()))
        threadNavigation.push({url:link.href,post_id:target[2],role:'continuation'});
    }
    // Identify author continuations before accessing text. Other readers'
    // replies provide only an author boundary, never body/hidden/link data.
    for(const {element,permalink,match} of selected) {
      let content=element.querySelector('[data-testid="tweetText"]');
      const otherStatusLink=root=>Array.from(root.querySelectorAll('a[href]')).find(a=>{
        const ident=a.pathname.match(/^\/[^/]+\/status\/(\d+)/)?.[1];
        return ident && ident!==match[2];
      });
      const quoted=element.querySelector('[data-testid="quoteTweet"]') ||
        Array.from(element.querySelectorAll('[role="link"]')).find(wrapper=>(wrapper.querySelector('[data-testid="tweetText"]') || wrapper.querySelector('video')) && otherStatusLink(wrapper));
      // A quote-only post has no commentary text. Never borrow the quoted
      // author's body/links/hidden data and attribute them to this author.
      if(content && quoted?.contains?.(content))content=null;
      const quoteLink=quoted && otherStatusLink(quoted);
      const quoteMatch=quoteLink?.pathname.match(/^\/([^/]+)\/status\/(\d+)/);
      if(quoteMatch) quoteURLs[quoteMatch[2]]=new URL('/'+quoteMatch[1]+'/status/'+quoteMatch[2],quoteLink.href).href;
      // Use explicit rendered relationship evidence when present; otherwise the
      // mediator labels its displayed-adjacency fallback rather than inventing
      // an observed parent relationship.
      const parent=parentId({element});
      const candidateMore=element.querySelector('[data-testid="tweet-text-show-more-link"]');
      const showMore=candidateMore && quoted?.contains?.(candidateMore)?null:candidateMore;
      const videos=captionVideos(element,quoted,match[2]);
      if(videos===null)return {schema_version:1,status:'scope-byte-limit'};
      const nativeArticle=anchorsOf(element).find(link=>!quoted?.contains?.(link) && /^\/i\/articles?\/[0-9]+\/?$/.test(link.pathname));
      const inlineArticle=[...element.querySelectorAll('[data-testid="twitterArticleReadView"],[data-testid="articleReadView"]')].filter(node=>!quoted?.contains?.(node));
      const images=[...element.querySelectorAll('[data-testid="tweetPhoto"] img')].filter(node=>!quoted?.contains?.(node) && !inlineArticle.some(article=>article.contains(node))).map(node=>({url:node.currentSrc||node.src||'',caption:node.alt||''}));
      if(inlineArticle.length>1 || images.length>32)return {schema_version:1,status:'scope-byte-limit'};
      if(!content && !videos.length && !quoteMatch && !nativeArticle && !inlineArticle.length && !images.length)continue;
      posts.push({post_id:match[2],author_id:match[1],url:permalink.href,text:content?.innerText||content?.textContent||'',timestamp:permalink.querySelector('time')?.getAttribute('datetime')||'',reply_to_id:parent||null,quote_id:quoteMatch?.[2]||null,expanded:!showMore,end_observed:!showMore,references:content?refs(content):[],hidden:content?hidden(content):[],videos,images,...(inlineArticle.length?{inline_article_url:permalink.href}:{}),...(nativeArticle?{native_article_url:nativeArticle.href}:{})});
    }
    const root=posts.find(p=>p.post_id===rootMatch[1]);
    if(!root) return {schema_version:1,status:'unsupported-platform-scope'};
    if(posts.length>limit || posts.reduce((n,p)=>n+p.text.length,0)>textLimit) return {schema_version:1,status:'scope-byte-limit'};
    const primary=posts;
    const viewportAtEnd=window.scrollY+window.innerHeight>=document.documentElement.scrollHeight-4;
    const loading=selected.some(({element})=>!!element.querySelector('[role=progressbar],[aria-busy="true"]'));
    return {schema_version:1,status:'captured',mode:'scope',quote_urls:quoteURLs,private_video_playlists:privateVideoPlaylists,private_video_identities:privateVideoIdentities,thread_navigation:threadNavigation,display_observation:{post_ids:primary.map(p=>p.post_id),boundary_observed:boundary,ambiguous_relationship:ambiguous,start_observed:!firstParent,viewport_at_end:viewportAtEnd,loading},data:{platform:'x',url:location.href,title:document.title,root_post_id:rootMatch[1],posts:primary,observation:{response_complete:document.readyState!=='loading',thread_end_observed:false}}};
  }
  if(['linkedin.com','www.linkedin.com'].includes(host)) {
    const element=document.querySelector('.feed-shared-update-v2[data-urn], [data-view-name="feed-full-update"]');
    if(!element) return {schema_version:1,status:'unsupported-platform-scope'};
    const authorLink=element.querySelector('.update-components-actor__meta-link[href], .feed-shared-actor__container-link[href]');
    const author=authorLink?.pathname; const postId=element.getAttribute('data-urn')||element.getAttribute('data-id');
    const content=element.querySelector('.feed-shared-update-v2__description, .update-components-text');
    if(!author || !postId || !content) return {schema_version:1,status:'unsupported-platform-scope'};
    // Inspect author/nesting before touching body, links or hidden content.
    const comments=[];
    const candidates=[...element.querySelectorAll('.comments-comment-item')].filter(comment=>{
      const parent=comment.parentElement?.closest('.comments-comment-item');
      const identity=comment.querySelector('.comments-post-meta__profile-link[href]')?.pathname;
      return !parent && identity===author;
    });
    const stamped=candidates.map(comment=>({comment,time:Date.parse(comment.querySelector('time[datetime]')?.getAttribute('datetime')||'')}));
    if(stamped.length && stamped.every(item=>Number.isFinite(item.time)))stamped.sort((a,b)=>a.time-b.time);
    const moreComments=element.querySelector('.comments-comments-list__load-more-comments-button, [data-control-name="load_more_comments"]');
    const busy=element.querySelector('[aria-busy="true"],.artdeco-loader');
    const list=element.querySelector('.comments-comments-list');
    const allLoaded=!!list&&!moreComments&&!busy;
    const orderVerified=stamped.length<=1 || stamped.every(item=>Number.isFinite(item.time));
    const first=allLoaded&&orderVerified?stamped[0]?.comment:null;
    if(first) {
      const body=first.querySelector('.comments-comment-item__main-content');
      if(body)comments.push({comment_id:first.getAttribute('data-id')||'first-author-comment',author_id:author,parent_id:postId,text:body.innerText||body.textContent||'',top_level:true,expanded:!body.querySelector('[aria-expanded="false"]'),references:refs(body)});
    }
    const owned=node=>!node.closest('.comments-comment-item') || node.closest('.comments-comment-item')===first;
    const media=[];
    for(const node of element.querySelectorAll('.update-components-image img, .feed-shared-image img, .update-components-video video')) {
      if(!owned(node) || node.localName==='video')continue;
      const original=node.currentSrc||node.getAttribute('src');
      const available=!!original&&!original.startsWith('blob:');
      media.push({kind:node.localName==='video'?'video':'image',url:available?original:location.href,caption:node.getAttribute('alt')||'',available});
    }
    for(const node of element.querySelectorAll('.update-components-document,.feed-shared-document')) {
      if(!owned(node))continue;
      const original=[...node.querySelectorAll('a[href]')].find(link=>/\.(?:pdf|pptx)$/i.test(link.pathname)||/\.(?:pdf|pptx)$/i.test(link.getAttribute('download')||''));
      media.push({kind:'presentation',url:original?.href||location.href,caption:node.getAttribute('aria-label')||node.querySelector('[data-document-title]')?.textContent||'',available:!!original});
    }
    if(comments.length>limit || media.length>100) return {schema_version:1,status:'scope-byte-limit'};
    const embedded=[];
    for(const node of element.querySelectorAll('object[data],embed[src],iframe[src],.update-components-document a[href],.feed-shared-document a[href],video track[src]')) {
      if(!owned(node))continue;
      const raw=node.getAttribute('data')||node.getAttribute('src')||node.getAttribute('href');
      let target;try{target=new URL(raw,location.href);}catch{continue;}
      if(node.localName==='track' && ['captions','subtitles'].includes(node.getAttribute('kind')))embedded.push({kind:'caption',url:target.href,language:node.getAttribute('srclang')||''});
      else if(!node.closest('.update-components-document,.feed-shared-document') && /\.(?:pdf|pptx)$/i.test(target.pathname))embedded.push({kind:'document',url:target.href});
    }
    const ownedVideos=[...element.querySelectorAll('video')].filter(owned);
    const videos=captionVideos({querySelectorAll:selector=>selector==='video'?ownedVideos:[]},null,postId);
    if(videos===null)return {schema_version:1,status:'scope-byte-limit'};
    const publication=element.querySelector('.update-components-actor time[datetime],.feed-shared-actor time[datetime],[itemprop="datePublished"]');
    return {schema_version:1,status:'captured',mode:'scope',data:{platform:'linkedin',url:location.href,title:document.title,post_id:postId,author_id:author,published_at:publication?.getAttribute('datetime')||publication?.getAttribute('content')||'',text:content.innerText||content.textContent||'',expanded:!content.querySelector('[aria-expanded="false"],.feed-shared-inline-show-more-text__see-more-less-toggle'),comments,media,references:refs(content),hidden:hidden(content),videos,embedded_objects:embedded,observation:{response_complete:document.readyState!=='loading',author_comments_end_observed:allLoaded&&orderVerified}}};
  }
  if(['youtube.com','www.youtube.com','m.youtube.com'].includes(host)) {
    const videoId=new URL(location.href).searchParams.get('v') || location.pathname.split('/')[2];
    if(!/^[A-Za-z0-9_-]{11}$/.test(videoId||'')) return {schema_version:1,status:'unsupported-platform-scope'};
    const renderer=document.querySelector('ytd-transcript-renderer');
    if(!renderer) return {schema_version:1,status:'transcript-unavailable'};
    const segments=Array.from(renderer.querySelectorAll('ytd-transcript-segment-renderer')).map(e=>({timestamp:e.querySelector('.segment-timestamp')?.textContent?.trim()||'',text:e.querySelector('.segment-text')?.textContent||''}));
    if(segments.length>limit) return {schema_version:1,status:'scope-byte-limit'};
    return {schema_version:1,status:'captured',mode:'scope',data:{platform:'youtube',url:location.href,title:document.querySelector('h1.ytd-watch-metadata')?.textContent||document.title,source_identity:videoId,transcript_source_url:location.href,published_at:document.querySelector('meta[itemprop="datePublished"]')?.getAttribute('content')||'',channel:document.querySelector('ytd-channel-name a')?.textContent||'',segments,observation:{response_complete:true,identity_verified:true,end_observed:!renderer.querySelector('[aria-busy="true"],ytd-continuation-item-renderer'),observed_segments:segments.length},references:[]}};
  }
  return {schema_version:1,status:'unsupported-platform-scope'};
})()
