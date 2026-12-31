/* Fixed passive original-post date projection. Never reads post/comment text. */
(() => {
  const unavailable=()=>({schema_version:1,status:'unsupported-platform-scope'});
  if(!['x.com','www.x.com','twitter.com','www.twitter.com'].includes(location.hostname))return unavailable();
  if(document.querySelector('iframe[src*="captcha"],[id*="captcha"],[class*="captcha"]'))
    return {schema_version:1,status:'bot-challenge'};
  const root=location.pathname.match(/^\/([^/]+)\/status\/([0-9]+)\/?$/);
  if(!root)return unavailable();
  const matches=[];
  const articles=document.querySelectorAll('article[data-testid="tweet"]');
  if(articles.length>256)return unavailable();
  for(const article of articles) {
    const links=article.querySelectorAll('a[href]');
    if(links.length>512)return unavailable();
    for(const link of links) {
      const identity=link.pathname.match(/^\/([^/]+)\/status\/([0-9]+)\/?$/);
      if(!identity || identity[1]!==root[1] || identity[2]!==root[2])continue;
      if(link.closest('article[data-testid="tweet"]')!==article || link.closest('[data-testid="quoteTweet"],blockquote'))continue;
      // A native timestamp anchor may explicitly carry role=link. Only an
      // enclosing interactive quote wrapper is foreign ownership evidence.
      const wrapper=link.closest('[role="link"]');
      if(wrapper && wrapper!==link)continue;
      const time=link.querySelector('time[datetime]');
      if(!time || time.closest('a[href]')!==link || time.closest('article[data-testid="tweet"]')!==article)continue;
      const stamp=time.getAttribute('datetime')||'';
      if(stamp.length>256)return unavailable();
      matches.push({permalink:link.href,published_at:stamp});
      if(matches.length>1)return unavailable();
    }
  }
  if(matches.length!==1 || document.readyState==='loading')return unavailable();
  return {schema_version:1,status:'captured',data:{platform:'x-publication',url:location.href,
    root_post_id:root[2],permalink:matches[0].permalink,published_at:matches[0].published_at,
    observation:{identity_verified:true,unique_root_time:true,response_complete:true}}};
})()
