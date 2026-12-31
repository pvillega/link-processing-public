/* Fixed root-identity and media counts only. No source strings leave this projection. */
(() => {
  const counts={x_root_time:0,x_root_first_time:0,x_root_text:0,x_root_photo:0,
    x_root_video:0,x_root_article:0,x_root_quote:0,x_root_card:0,
    x_root_article_read:0,x_root_richtext:0,x_root_draft_blocks:0,x_root_characters:0,
    x_after_same_author:0,x_after_different_author:0,x_after_reply_parent:0,
    x_between_more_articles:0,x_between_more_from:0,x_between_discover_more:0,x_between_replies:0};
  const readerSelectors={
    x_reader:'[data-testid="twitterArticleReadView"],[data-testid="articleReadView"]',
    x_reader_title:'[data-testid="twitter-article-title"],[data-testid="twitterArticleReadViewTitle"]',
    x_reader_richtext:'[data-testid="twitterArticleRichTextView"],[data-testid="longformRichTextComponent"],[data-testid="twitter-article-rich-text-view"]',
    x_reader_draft:'.public-DraftEditor-content,.DraftEditor-root',
    x_reader_blocks:'[data-block="true"]',
    x_reader_primary:'[data-testid="primaryColumn"]',
    x_reader_dialog:'[role="dialog"]',
    x_reader_editable:'[contenteditable="false"]',
    x_reader_iframe:'iframe',
    x_reader_body:'body',
    x_reader_body_children:'body > *',
    x_reader_title_hyphen:'[data-testid="twitter-article-title"]',
    x_reader_title_camel:'[data-testid="twitterArticleReadViewTitle"]'};
  for(const key of Object.keys(readerSelectors))counts[key]=0;
  const relationships=['x_reader_in_tweet','x_reader_in_article','x_reader_title_inside',
    'x_reader_richtext_inside','x_reader_outer_richtext','x_reader_blocks_inside',
    'x_reader_h1_inside','x_reader_h2_inside','x_reader_p_inside','x_reader_time_inside',
    'x_reader_author_inside','x_reader_own_status_inside','x_reader_title_in_richtext',
    'x_reader_photos_inside','x_reader_canonical_matches'];
  for(const key of relationships)counts[key]=0;
  if(!['x.com','www.x.com','twitter.com','www.twitter.com'].includes(location.hostname))return counts;
  for(const [key,selector] of Object.entries(readerSelectors))counts[key]=Math.min(1000,document.querySelectorAll(selector).length);
  const author=location.pathname.match(/^\/([^/]+)\/status\/[0-9]+/)?.[1]?.toLowerCase();
  for(const node of document.querySelectorAll('head link[rel="canonical"][href]')) {
    try{const url=new URL(node.getAttribute('href'),location.href);if(url.href===location.href)counts.x_reader_canonical_matches++;}catch{}
  }
  for(const reader of document.querySelectorAll(readerSelectors.x_reader)) {
    counts.x_reader_in_tweet+=Number(!!reader.closest('article[data-testid="tweet"]'));
    counts.x_reader_in_article+=Number(!!reader.closest('article'));
    for(const [key,selector] of Object.entries({x_reader_title_inside:readerSelectors.x_reader_title,
      x_reader_richtext_inside:readerSelectors.x_reader_richtext,x_reader_blocks_inside:'[data-block="true"]',
      x_reader_h1_inside:'h1',x_reader_h2_inside:'h2',x_reader_p_inside:'p',
      x_reader_time_inside:'time',x_reader_photos_inside:'[data-testid="tweetPhoto"] img'}))counts[key]+=reader.querySelectorAll(selector).length;
    const rich=[...reader.querySelectorAll(readerSelectors.x_reader_richtext)];
    counts.x_reader_outer_richtext+=rich.filter(node=>!rich.some(other=>other!==node && other.contains(node))).length;
    counts.x_reader_title_in_richtext+=[...reader.querySelectorAll(readerSelectors.x_reader_title)].filter(node=>rich.some(body=>body.contains(node))).length;
    for(const link of reader.querySelectorAll('a[href]'))try{
      const url=new URL(link.getAttribute('href'),location.href);
      if(url.origin!==location.origin)continue;
      if(author && url.pathname.toLowerCase()==='/'+author)counts.x_reader_author_inside++;
      if(url.pathname===location.pathname)counts.x_reader_own_status_inside++;
    }catch{}
  }
  const target=location.pathname.match(/^\/[^/]+\/status\/(\d+)/)?.[1];
  if(!target)return counts;
  for(const article of [...document.querySelectorAll('article[data-testid="tweet"]')].slice(0,1000)) {
    const links=[...article.querySelectorAll('a[href]')].filter(link=>
      link.querySelector('time') && /\/status\/\d+/.test(link.pathname));
    const matches=link=>link.pathname.match(/^\/[^/]+\/status\/(\d+)/)?.[1]===target;
    counts.x_root_time+=links.filter(matches).length;
    if(!links[0] || !matches(links[0]))continue;
    const owner=links[0].pathname.match(/^\/([^/]+)\/status\//)?.[1]?.toLowerCase();
    const following=[...document.querySelectorAll('article[data-testid="tweet"]')].filter(node=>
      node!==article && !article.contains(node) && (article.compareDocumentPosition(node)&4));
    for(const node of following) {
      const link=[...node.querySelectorAll('a[href]')].find(link=>link.querySelector('time') && /^\/[^/]+\/status\/\d+/.test(link.pathname));
      if(!link)continue;
      const same=link.pathname.match(/^\/([^/]+)\/status\//)?.[1]?.toLowerCase()===owner;
      counts[same?'x_after_same_author':'x_after_different_author']++;
      if(node.getAttribute('data-reply-to-id') || node.getAttribute('data-in-reply-to-status-id') || node.querySelector('a[rel="in-reply-to"],a[data-testid="reply-parent"]'))counts.x_after_reply_parent++;
    }
    const next=following[0];
    if(next)for(const node of document.querySelectorAll('h2,h3,[role="heading"],span')) {
      if(node.closest('article[data-testid="tweet"]') || !(article.compareDocumentPosition(node)&4) || !(node.compareDocumentPosition(next)&4))continue;
      const text=(node.textContent||'').trim();
      if(/^More articles\b/i.test(text))counts.x_between_more_articles++;
      if(/^More from\b/i.test(text))counts.x_between_more_from++;
      if(/^Discover more$/i.test(text))counts.x_between_discover_more++;
      if(/^(?:Replies|Relevant replies|All replies)$/i.test(text))counts.x_between_replies++;
    }
    counts.x_root_first_time++;
    counts.x_root_characters+=(article.innerText||article.textContent||'').length;
    for(const [key,selector] of Object.entries({x_root_text:'[data-testid="tweetText"]',
      x_root_photo:'[data-testid="tweetPhoto"] img',x_root_video:'video',
      x_root_article:'a[href^="/i/article"]',x_root_quote:'[data-testid="quoteTweet"]',
      x_root_card:'[data-testid="card.wrapper"]',
      x_root_article_read:'[data-testid="twitterArticleReadView"],[data-testid="articleReadView"]',
      x_root_richtext:'[data-testid="twitterArticleRichTextView"],[data-testid="longformRichTextComponent"],[data-testid="twitter-article-rich-text-view"]',
      x_root_draft_blocks:'[data-block="true"]'}))
      counts[key]+=article.querySelectorAll(selector).length;
  }
  return Object.fromEntries(Object.entries(counts).map(([key,value])=>[key,Math.min(1000,value)]));
})()
