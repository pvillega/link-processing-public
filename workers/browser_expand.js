/* Only installed source expansion controls, never source-selected actions. */
(() => {
  const host=location.hostname;
  let selector; let scope=document;
  if(['x.com','www.x.com','twitter.com','www.twitter.com'].includes(host)) {
    if(/^\/i\/trending\/[0-9]+$/.test(location.pathname)) {
      scope=document.querySelector('[data-testid="primaryColumn"]');
      if(!scope) return {schema_version:1,expanded:false};
      const tabs=scope.querySelector('[role="tablist"]') || scope.querySelector('nav');
      const top=tabs && Array.from(tabs.querySelectorAll('[role="tab"]')).find(tab=>
        (tab.getAttribute('aria-label')||tab.textContent||'').trim()==='Top');
      if(top && top.getAttribute('aria-selected')!=='true') {
        if(top.closest('form') || top.getAttribute('type')==='submit') return {schema_version:1,expanded:false};
        if(top.getAttribute('href')) {
          let target;try{target=new URL(top.href,location.href);}catch{return {schema_version:1,expanded:false};}
          if(target.origin!==new URL(location.href).origin || target.pathname!==location.pathname || target.search)return {schema_version:1,expanded:false};
        }
        top.click();
        return {schema_version:1,expanded:true,control:'story-top-tab'};
      }
      const summary=scope.querySelector('[data-testid="storySummary"], [data-testid="trendDescription"]');
      const more=summary?.querySelector('[data-testid="tweet-text-show-more-link"], button[aria-expanded="false"]');
      if(!more || more.closest('form') || more.getAttribute('href') || more.getAttribute('type')==='submit') return {schema_version:1,expanded:false};
      more.click();
      return {schema_version:1,expanded:true,control:'story-summary'};
    }
    const rootId=location.pathname.match(/^\/[^/]+\/status\/(\d+)/)?.[1];
    scope=Array.from(document.querySelectorAll('article[data-testid="tweet"]')).find(article=>
      Array.from(article.querySelectorAll('a[href]')).some(link=>link.querySelector('time') && link.pathname.match(/\/status\/(\d+)/)?.[1]===rootId));
    if(!rootId || !scope) return {schema_version:1,expanded:false};
    const quote=scope.querySelector('[data-testid="quoteTweet"]') ||
      Array.from(scope.querySelectorAll('[role="link"]')).find(wrapper=>wrapper.querySelector('[data-testid="tweetText"]') &&
        Array.from(wrapper.querySelectorAll('a[href]')).some(link=>{
          const id=link.pathname.match(/\/status\/([0-9]+)/)?.[1];
          return id && id!==rootId;
        }));
    const candidate=scope.querySelector('[data-testid="tweet-text-show-more-link"]');
    // Each quoted original is expanded after its own permitted navigation.
    if(candidate && quote?.contains?.(candidate)) return {schema_version:1,expanded:false};
    selector='[data-testid="tweet-text-show-more-link"]';
  }
  else if(['linkedin.com','www.linkedin.com'].includes(host)) {
    scope=document.querySelector('.feed-shared-update-v2[data-urn], [data-view-name="feed-full-update"]');
    if(!scope)return {schema_version:1,expanded:false};
    const post=scope.querySelector('.feed-shared-update-v2__description, .update-components-text');
    const postMore=post?.querySelector('button.feed-shared-inline-show-more-text__see-more-less-toggle,button[aria-expanded="false"]');
    const load=scope.querySelector('button.comments-comments-list__load-more-comments-button,button[data-control-name="load_more_comments"]');
    let element=postMore||load;
    if(!element) {
      const author=scope.querySelector('.update-components-actor__meta-link[href], .feed-shared-actor__container-link[href]')?.pathname;
      const comments=[...scope.querySelectorAll('.comments-comment-item')].filter(node=>
        !node.parentElement?.closest('.comments-comment-item') && node.querySelector('.comments-post-meta__profile-link[href]')?.pathname===author);
      const times=comments.map(node=>Date.parse(node.querySelector('time[datetime]')?.getAttribute('datetime')||''));
      if(comments.length>1 && !times.every(Number.isFinite))return {schema_version:1,expanded:false};
      const first=comments.map((node,index)=>({node,time:times[index]})).sort((a,b)=>a.time-b.time)[0]?.node;
      element=first?.querySelector('.comments-comment-item__main-content button[aria-expanded="false"]');
    }
    if(!element || element.closest('form') || element.getAttribute('href') || element.getAttribute('type')==='submit')return {schema_version:1,expanded:false};
    element.click();return {schema_version:1,expanded:true};
  }
  else if(['youtube.com','www.youtube.com','m.youtube.com'].includes(host)) selector='ytd-video-description-transcript-section-renderer button';
  else return {schema_version:1,expanded:false};
  const element=scope.querySelector(selector);
  if(!element || element.closest('form') || element.getAttribute('href') || element.getAttribute('type')==='submit') return {schema_version:1,expanded:false};
  const before=element.getAttribute('aria-expanded');
  element.click();
  return {schema_version:1,expanded:true,before:before==='false'};
})()
