/* Fixed Substack prompt inspection/dismissal. Never submit or remove a node. */
((act=false) => {
  const host=location.hostname.toLowerCase();
  if(host!=='substack.com' && !host.endsWith('.substack.com'))return {schema_version:1,status:'not-applicable'};
  const visible=node=>{
    if(!node)return false;
    for(let parent=node;parent;parent=parent.parentElement) {
      const style=getComputedStyle(parent);
      if(parent.hidden || parent.getAttribute('aria-hidden')==='true' || style.display==='none' || style.visibility==='hidden')return false;
    }
    const rect=node.getBoundingClientRect();
    return rect.width>0 && rect.height>0 && rect.bottom>0 && rect.top<innerHeight;
  };
  const dismissal=node=>/^(?:no,? thanks|continue reading|let me read it first)$/i.test((node.textContent||'').trim());
  const bounded=number=>Math.min(1000,number);
  const counts={
    visible_dialogs:bounded([...document.querySelectorAll('[role="dialog"],[aria-modal="true"]')].filter(visible).length),
    visible_email_inputs:bounded([...document.querySelectorAll('input[type="email"]')].filter(visible).length),
    visible_dismissal_controls:bounded([...document.querySelectorAll('button,a,[role="button"]')].filter(node=>visible(node)&&dismissal(node)).length),
    matched_prompts:0,eligible_controls:0,
  };
  const finish=(status,extra={})=>({schema_version:1,status,...extra,counts});
  const roots=[...document.querySelectorAll('[role="dialog"],[aria-modal="true"],.subscribe-dialog,.subscription-widget-wrap,.preloads')]
    .filter(node=>visible(node) && [...node.querySelectorAll('input[type="email"]')].some(visible) &&
      (node.matches('[role="dialog"],[aria-modal="true"],.subscribe-dialog') || getComputedStyle(node).position==='fixed'));
  // Current Substack overlays can use a fixed-position wrapper with no dialog
  // role. The email form and the safe dismissal can be siblings inside it.
  for(const control of document.querySelectorAll('button,a,[role="button"]')) {
    if(!visible(control)||!dismissal(control))continue;
    for(let parent=control.parentElement;parent&&parent!==document.body&&parent!==document.documentElement;parent=parent.parentElement) {
      if(getComputedStyle(parent).position==='fixed' && visible(parent) &&
         [...parent.querySelectorAll('input[type="email"]')].some(visible) && !roots.includes(parent))roots.push(parent);
    }
  }
  // The welcome interstitial uses a page-level email form instead of a dialog.
  if(!roots.length)for(const form of document.querySelectorAll('form')) {
    if(visible(form) && form.querySelector('input[type="email"]') &&
       [...form.querySelectorAll('button,a,[role="button"]')].some(dismissal))roots.push(form);
  }
  const candidates=[];
  for(const root of roots)for(const node of root.querySelectorAll('button,a,[role="button"]')) {
    if(!visible(node) || node.disabled || node.getAttribute('aria-disabled')==='true' || node.closest('form') && node.localName==='button' && (node.getAttribute('type')||'submit').toLowerCase()!=='button' || node.getAttribute('type')?.toLowerCase()==='submit')continue;
    if(!dismissal(node))continue;
    const href=node.getAttribute('href');
    if(href) {
      let target;try{target=new URL(href,location.href);}catch{continue;}
      if(target.href!==location.href || target.username || target.password || node.getAttribute('target') && node.getAttribute('target')!=='_self' || node.hasAttribute('download'))continue;
    }
    if(!candidates.includes(node))candidates.push(node);
  }
  counts.matched_prompts=bounded(roots.length);counts.eligible_controls=bounded(candidates.length);
  if(!roots.length)return finish('not-present');
  if(candidates.length!==1)return finish('ambiguous',{candidate_count:Math.min(100,candidates.length)});
  if(act)candidates[0].click();
  return finish(act?'clicked':'dismissible',{candidate_count:1});
})
