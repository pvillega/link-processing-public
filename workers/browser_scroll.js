/* Fixed finite source reading operation. No caller-supplied target or value. */
(() => {
  if(!['x.com','www.x.com','twitter.com','www.twitter.com'].includes(location.hostname)) return {schema_version:1,scrolled:false};
  if(!/^\/i\/trending\/[0-9]+$/.test(location.pathname)) return {schema_version:1,scrolled:false};
  const previous=window.scrollY;
  window.scrollBy({top:Math.min(800,window.innerHeight),left:0,behavior:'instant'});
  return {schema_version:1,scrolled:window.scrollY!==previous};
})()
