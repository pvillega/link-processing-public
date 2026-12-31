/* Fixed, payload-free shape around a unique article heading. */
(() => {
  const foreign='nav,aside,footer,[role=navigation],form,blockquote,.comments,#comments,.comment-list,.recommendations,[role=dialog],[aria-modal=true]';
  const titles=[...document.querySelectorAll('h1')].filter(node=>!node.closest(foreign));
  const tags=['div','section','article','main','header','body','html'];
  const counts={structure_titles:Math.min(1000,titles.length)};
  let node=titles.length===1?titles[0].parentElement:null;
  for(let depth=0;depth<12;depth++) {
    const prefix='structure_a'+depth+'_';
    const owned=selector=>node?[...node.querySelectorAll(selector)].filter(child=>!child.closest(foreign)):[];
    counts[prefix+'tag']=node?tags.indexOf(node.localName)+1||8:0;
    counts[prefix+'p']=Math.min(1000,owned('p').length);
    counts[prefix+'prose']=Math.min(1000,owned('p').filter(child=>(child.textContent||'').trim().length>=80).length);
    counts[prefix+'h1']=Math.min(1000,owned('h1').length);
    counts[prefix+'h2']=Math.min(1000,owned('h2').length);
    counts[prefix+'time']=Math.min(1000,owned('time').length);
    counts[prefix+'children']=Math.min(1000,node?.children.length||0);
    counts[prefix+'article']=Math.min(1000,owned('article').length);
    counts[prefix+'section']=Math.min(1000,owned('section').length);
    if(node)node=node.parentElement;
  }
  return counts;
})()
