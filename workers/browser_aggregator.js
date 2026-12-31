/* Installed post scopes for aggregators. Reader comments never enter the clone. */
(() => {
  const current=new URL(location.href),host=current.hostname,path=current.pathname;
  let roots=[],identity='';
  if(['reddit.com','www.reddit.com','old.reddit.com','new.reddit.com'].includes(host)) {
    identity=path.match(/\/comments\/([A-Za-z0-9]+)/)?.[1]||'';
    roots=[...document.querySelectorAll('shreddit-post,.thing.link[data-fullname]')].filter(node=>
      [node.getAttribute('id'),node.getAttribute('post-id'),node.getAttribute('data-fullname')].some(value=>value==='t3_'+identity));
  } else if(host==='bsky.app') {
    identity=path.match(/^\/profile\/[^/]+\/post\/([A-Za-z0-9]+)$/)?.[1]||'';
    roots=[...document.querySelectorAll('[data-testid^="postThreadItem"]')].filter(node=>
      [...node.querySelectorAll('a[href]')].some(link=>new URL(link.href,current).pathname===path));
    roots=roots.filter(node=>!roots.some(other=>other!==node&&node.contains(other)));
  } else if(host==='news.ycombinator.com') {
    identity=current.searchParams.get('id')||'';
    const submissions=[...document.querySelectorAll('tr.athing[id]')].filter(node=>node.getAttribute('id')===identity);
    if(submissions.length===1) {
      const wrapper=document.createElement('article');
      wrapper.appendChild(submissions[0].cloneNode(true));
      const body=document.querySelector('.toptext');
      if(body)wrapper.appendChild(body.cloneNode(true));
      roots=[wrapper];
    }
  } else if(host==='lobste.rs') {
    identity=path.match(/^\/s\/([A-Za-z0-9]+)/)?.[1]||'';
    roots=[...document.querySelectorAll('.story[data-shortid],.story[id]')].filter(node=>
      node.getAttribute('data-shortid')===identity||node.getAttribute('id')==='story_'+identity);
  } else {
    // Other registered platforms need an owned post permalink in one article.
    // A generic feed container or a platform homepage is never sufficient.
    roots=[...document.querySelectorAll('article,[itemtype$="SocialMediaPosting"]')].filter(node=>
      [...node.querySelectorAll('a[href]')].some(link=>{
        let target;try{target=new URL(link.href,current);}catch{return false;}
        return target.origin===current.origin&&target.pathname===path&&
          (link.querySelector('time')||link.getAttribute('rel')?.split(/\s+/).includes('bookmark'));
      }));
    identity=path;
  }
  if(!identity||roots.length!==1)return {schema_version:1,status:'unsupported-main-scope'};
  const root=roots[0],clone=root.cloneNode(true);
  clone.querySelectorAll('nav,aside,form,input,button,shreddit-comment,.comment,.comments,.commentarea,[data-testid*="reply"],.recommendations').forEach(node=>node.remove());
  const article=document.createElement('article');article.appendChild(clone);
  const header=document.createElement('head');
  const title=document.createElement('title');title.textContent=document.title;header.appendChild(title);
  const h=document.createElement('html');h.appendChild(header);
  const body=document.createElement('body');body.appendChild(article);h.appendChild(body);
  if(new TextEncoder().encode(h.outerHTML).length>16*1024*1024)return {schema_version:1,status:'scope-byte-limit'};
  return {schema_version:1,status:'captured',html:h.outerHTML,url:location.href,
    complete:document.readyState!=='loading'&&!root.querySelector('[aria-busy="true"],[data-truncated="true"]'),
    end_observed:!root.querySelector('[aria-busy="true"],[data-truncated="true"]')};
})()
