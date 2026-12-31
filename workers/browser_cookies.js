/* Explicit owner-requested rejection only. Never accept, submit, or navigate. */
((act=false) => {
  const visible=node=>{
    for(let current=node;current;current=current.parentElement) {
      const style=getComputedStyle(current);
      if(current.hidden||current.getAttribute('aria-hidden')==='true'||style.display==='none'||style.visibility==='hidden'||style.opacity==='0')return false;
    }
    const rect=node.getBoundingClientRect();
    return rect.width>0&&rect.height>0&&rect.bottom>0&&rect.top<innerHeight;
  };
  const roots=[...document.querySelectorAll('[role=dialog],[aria-modal=true],footer,[id*="cookie" i],[class*="cookie" i],#onetrust-banner-sdk')]
    .filter(node=>visible(node)&&/\bcookies?\b/i.test(node.textContent||'')&&
      (node.matches('[role=dialog],[aria-modal=true],#onetrust-banner-sdk')||['fixed','sticky'].includes(getComputedStyle(node).position)));
  const candidates=[],seen=new Set();
  const counts={matched_banners:Math.min(1000,roots.length),eligible_controls:0,
    visible_controls:0,reject_labels:0,reject_prefix_labels:0,disabled_controls:0,submit_controls:0,navigation_controls:0,fragment_links:0,script_links:0};
  const controls='button,a,[role=button],span,div';
  const normalized=node=>(node.textContent||'').replace(/\s+/g,' ').trim();
  const rejectLabel=label=>/^(?:reject(?: all(?: cookies)?)?|reject optional cookies|necessary cookies only|rechazar(?: tod[oa]s?)?)$/i.test(label);
  for(const root of roots)for(const labelNode of root.querySelectorAll(controls)) {
    if(!visible(labelNode))continue;
    const label=normalized(labelNode);
    // A span or div can be the visible event-delegated reject control. Resolve
    // a surrounding native action first so nested text never hides its target,
    // form submission, disabled state, or duplicate identity.
    if([...labelNode.querySelectorAll(controls)].some(child=>visible(child)&&rejectLabel(normalized(child))))continue;
    const node=labelNode.closest('button,a,[role=button]')||labelNode;
    if(seen.has(node))continue;
    seen.add(node);counts.visible_controls++;
    if(/^(?:reject|rechazar)\b/i.test(label))counts.reject_prefix_labels++;
    if(!rejectLabel(label))continue;
    counts.reject_labels++;
    if(node.disabled||node.closest('[disabled],[aria-disabled="true"]')){counts.disabled_controls++;continue;}
    if(node.parentElement?.closest('button,a,[role=button]')){counts.navigation_controls++;continue;}
    if(node.getAttribute('type')?.toLowerCase()==='submit'||node.hasAttribute('form')||
      (node.closest('form')&&node.localName==='button'&&(node.getAttribute('type')||'submit').toLowerCase()!=='button')){counts.submit_controls++;continue;}
    if(node.hasAttribute('download')||(node.getAttribute('target')&&node.getAttribute('target')!=='_self')){counts.navigation_controls++;continue;}
    const href=node.getAttribute('href');
    if(href) {
      let target;try{target=new URL(href,location.href);}catch{continue;}
      if(href.startsWith('#'))counts.fragment_links++;
      if(target.protocol==='javascript:')counts.script_links++;
      if(target.href!==location.href||target.username||target.password){counts.navigation_controls++;continue;}
    }
    if(!candidates.includes(node))candidates.push(node);
  }
  counts.eligible_controls=candidates.length;
  for(const key of Object.keys(counts))counts[key]=Math.min(1000,counts[key]);
  if(!roots.length)return {schema_version:1,status:'not-present',counts};
  if(candidates.length!==1)return {schema_version:1,status:'ambiguous',counts};
  if(act)candidates[0].click();
  return {schema_version:1,status:act?'clicked':'dismissible',counts};
})
