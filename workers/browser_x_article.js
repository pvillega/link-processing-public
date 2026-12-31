/* Fixed X article DOM selection. Returned nodes stay inside the mediator;
 * neither page text nor page-provided selectors become coordinator input. */
((diagnostics=false) => {
  const fail=code=>diagnostics?{failure:code,standalone:false}:null;
  if(!['x.com','www.x.com','twitter.com','www.twitter.com'].includes(location.hostname))return fail(1);
  const current=new URL(location.href);
  const status=current.pathname.match(/^\/([^/]+)\/status\/([0-9]+)\/?$/);
  const native=/^\/i\/articles?\/[0-9]+\/?$/.test(current.pathname);
  if(!status && !native)return fail(2);
  const readSelector='[data-testid="twitterArticleReadView"],[data-testid="articleReadView"]';
  const titleSelector='[data-testid="twitter-article-title"],[data-testid="twitterArticleReadViewTitle"]';
  const richSelector='[data-testid="twitterArticleRichTextView"],[data-testid="longformRichTextComponent"],[data-testid="twitter-article-rich-text-view"]';
  const foreign='nav,aside,[role="navigation"],[data-testid="quoteTweet"]';
  const readers=[...document.querySelectorAll(readSelector)].filter(node=>!node.closest(foreign));
  let reader,owner=null,author='',published='';
  if(status) {
    const owners=[...document.querySelectorAll('article[data-testid="tweet"]')].filter(node=>{
      const link=[...node.querySelectorAll('a[href]')].find(link=>link.querySelector('time') && /\/status\/[0-9]+/.test(new URL(link.getAttribute('href'),current).pathname));
      return link && new URL(link.getAttribute('href'),current).pathname.match(/\/status\/([0-9]+)/)?.[1]===status[2];
    });
    const owned=owners.length===1?readers.filter(node=>owners[0].contains(node)):[];
    if(owned.length===1) {
      reader=owned[0];owner=owners[0];
      const link=[...owner.querySelectorAll('a[href]')].find(link=>link.querySelector('time') && /\/status\/[0-9]+/.test(new URL(link.getAttribute('href'),current).pathname));
      author=new URL(link.getAttribute('href'),current).pathname.match(/^\/([^/]+)\/status\//)?.[1]||'';
      published=link.querySelector('time')?.getAttribute('datetime')||'';
    } else {
      // The standalone reader has no owning status-time anchor. Require an
      // exact canonical identity and an observed matching author profile in
      // its own header, outside the body. Never select a recommended article.
      const canonical=[...document.querySelectorAll('head link[rel="canonical"][href]')];
      if(readers.length!==1 || canonical.length!==1)return fail(3);
      let identity;try{identity=new URL(canonical[0].getAttribute('href'),current);}catch{return fail(4);}
      if(identity.href!==current.href)return fail(5);
      reader=readers[0];owner=reader.closest('article[data-testid="tweet"]');
      const bodies=[...reader.querySelectorAll(richSelector)];
      const headerProfiles=owner?[...owner.querySelectorAll('[data-testid="User-Name"] a[href]')].filter(link=>
        !reader.contains(link) && !link.closest('[data-testid="quoteTweet"]')):[];
      const profiles=[...reader.querySelectorAll('a[href]'),...headerProfiles].filter(link=>{
        if(bodies.some(body=>body.contains(link)) || link.closest(foreign))return false;
        let url;try{url=new URL(link.getAttribute('href'),current);}catch{return false;}
        return url.origin===current.origin && url.pathname.toLowerCase()==='/'+status[1].toLowerCase() && !url.search && !url.hash;
      });
      if(!profiles.length)return fail(6);
      author=new URL(profiles[0].getAttribute('href'),current).pathname.slice(1);
    }
  } else {
    if(readers.length!==1)return fail(7);
    reader=readers[0];
  }
  const explicit=[...reader.querySelectorAll(titleSelector)];
  const titles=explicit.length?explicit:[...reader.querySelectorAll('h1')];
  if(titles.length!==1)return fail(8);
  const title=titles[0];
  const rich=[...reader.querySelectorAll(richSelector)];
  const outer=rich.filter(node=>!rich.some(other=>other!==node && other.contains(node)));
  if(outer.length>1 || outer.some(node=>node.contains(title)))return fail(9);
  const body=outer[0]||reader;
  if(body===reader && explicit.length)return fail(10);
  if(!published && body!==reader) {
    const times=[...reader.querySelectorAll('time[datetime]')].filter(node=>!body.contains(node) &&
      !node.closest('.updated,.modified,[itemprop="dateModified"],'+foreign));
    if(times.length===1)published=times[0].getAttribute('datetime')||'';
  }
  const outside=selector=>owner && [...owner.querySelectorAll(selector)].some(node=>!reader.contains(node));
  const parent=owner && (owner.getAttribute('data-reply-to-id') || owner.getAttribute('data-in-reply-to-status-id'));
  const standalone=!!status && !parent && !outside('[data-testid="tweetText"],[data-testid="quoteTweet"],video,[data-testid="tweetPhoto"],a[rel="in-reply-to"],a[data-testid="reply-parent"]') &&
    !outside('a[href^="/i/article"]') && !(owner && [...owner.querySelectorAll('a[href]')].some(link=>
      !reader.contains(link) && /^(?:show this thread|show thread|continue thread)$/i.test((link.textContent||'').trim())));
  if(diagnostics)return {failure:0,standalone};
  return {reader,title,body,owner,author,published,standalone};
})
