/* Fixed lexical/ownership counts only. Never return date text or source prose. */
(() => {
  const counts={content_date_before_sections:0,content_date_owned_before_sections:0,
    content_date_iso:0,content_date_english:0,content_date_publication_prefix:0,
    content_date_byline_prefix:0,content_date_datetime:0,content_date_time:0,content_date_self_permalink:0,
    content_date_iso_prefix:0,content_date_iso_utc:0,content_date_before_comments:0,content_comment_heading:0,
    content_date_english_substring:0,content_date_weekday_prefix:0,content_date_clock:0,content_date_utc_suffix:0,
    main_time:0,main_date_class:0,main_publication_property:0,main_numeric_date:0,main_danish_date:0,
    main_numeric_date_class:0,main_numeric_date_before_sections:0};
  const main=document.querySelector('main,[role="main"]');
  if(main) {
    counts.main_time=Math.min(1000,main.querySelectorAll('time').length);
    counts.main_date_class=Math.min(1000,main.querySelectorAll('[class*="date"],[class*="Date"]').length);
    counts.main_publication_property=Math.min(1000,main.querySelectorAll('[itemprop~="datePublished"],.published,.dt-published').length);
    for(const node of [...main.querySelectorAll('p,span,div,time')].slice(0,10000)) {
      if(node.children.length || node.closest('nav,aside,footer,.comments,#comments'))continue;
      const text=(node.textContent||'').replace(/\s+/g,' ').trim();
      if(/^(?:Dato: ?|Publiceret: ?)?[0-9]{1,2}[.\/-][0-9]{1,2}[.\/-][0-9]{4}$/.test(text)) {
        counts.main_numeric_date++;
        if(node.closest('[class*="date"],[class*="Date"]'))counts.main_numeric_date_class++;
        if(![...main.querySelectorAll('h2,h3')].some(heading=>heading.compareDocumentPosition(node)&4))counts.main_numeric_date_before_sections++;
      }
      if(/^(?:Dato: ?|Publiceret: ?)?[0-9]{1,2}\.? (?:januar|februar|marts|april|maj|juni|juli|august|september|oktober|november|december) [0-9]{4}$/i.test(text))counts.main_danish_date++;
    }
  }
  const roots=document.querySelectorAll('.content');
  if(roots.length!==1)return counts;
  const root=roots[0],fields=root.querySelectorAll('.date,.post-date');
  const comments=[...root.querySelectorAll('h2,h3')].filter(node=>/^Comments\b/i.test((node.textContent||'').trim()));
  counts.content_comment_heading=Math.min(1000,comments.length);
  if(fields.length>1000)return counts;
  const months='(?:January|Jan|February|Feb|March|Mar|April|Apr|May|June|Jun|July|Jul|August|Aug|September|Sep|Sept|October|Oct|November|Nov|December|Dec)';
  const date='(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|'+months+' [0-9]{1,2},? [0-9]{4}|[0-9]{1,2} '+months+' [0-9]{4})';
  const english=new RegExp('^(?:'+months+' [0-9]{1,2},? [0-9]{4}|[0-9]{1,2} '+months+' [0-9]{4})$');
  const publication=new RegExp('^(?:Published|Posted)(?::| on)? '+date+'$');
  const byline=new RegExp('^by [A-Za-z .\u0027-]{1,80} on '+date+'$', 'i');
  for(const field of fields) {
    const text=(field.textContent||'').replace(/\s+/g,' ').trim();
    if(new RegExp(date).test(text))counts.content_date_english_substring++;
    if(/^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s/i.test(text))counts.content_date_weekday_prefix++;
    if(/\b[0-9]{1,2}:[0-9]{2}\b/.test(text))counts.content_date_clock++;
    if(/\bUTC$/.test(text))counts.content_date_utc_suffix++;
    if(comments.length===1 && (field.compareDocumentPosition(comments[0])&4))counts.content_date_before_comments++;
    if(/^[0-9]{4}-[0-9]{2}-[0-9]{2}(?:\s|$)/.test(text))counts.content_date_iso_prefix++;
    if(/^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{1,2}:[0-9]{2}(?::[0-9]{2})? UTC$/.test(text))counts.content_date_iso_utc++;
    const before=![...root.querySelectorAll('h2,h3')].some(node=>node.compareDocumentPosition(field)&4);
    if(before)counts.content_date_before_sections++;
    const foreign=field.closest('blockquote,footer,aside,article,[itemprop="articleBody"],.comments,#comments,.comment-list,.recommendations,.updates,.updated,.update');
    if(before && !foreign)counts.content_date_owned_before_sections++;
    if(text.length<=256) {
      if(/^[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2}))?$/.test(text))counts.content_date_iso++;
      if(english.test(text))counts.content_date_english++;
      if(publication.test(text))counts.content_date_publication_prefix++;
      if(byline.test(text))counts.content_date_byline_prefix++;
    }
    if(field.matches('time[datetime]') || field.querySelector('time[datetime]'))counts.content_date_datetime++;
    if(field.matches('time') || field.querySelector('time'))counts.content_date_time++;
    const links=[...field.querySelectorAll('a[href]')];
    if(field.matches('a[href]'))links.push(field);
    if(links.some(link=>{try{const target=new URL(link.getAttribute('href'),location.href),current=new URL(location.href);return target.origin===current.origin&&target.pathname===current.pathname&&!target.search;}catch{return false;}}))counts.content_date_self_permalink++;
  }
  return counts;
})()
