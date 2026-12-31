/** Generic source-owned publication evidence. Runs only in the offline worker. */
const months={January:1,Jan:1,February:2,Feb:2,March:3,Mar:3,April:4,Apr:4,May:5,June:6,Jun:6,July:7,Jul:7,August:8,Aug:8,September:9,Sep:9,Sept:9,October:10,Oct:10,November:11,Nov:11,December:12,Dec:12};
const weekdays=['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
const prefix=/^(?:Originally published|First published|Date published|Publication date|Published|Posted)(?::| on)?\s+/i;

function numericOrder(language) {
  const parts=language.toLowerCase().split('-');
  if(parts.some(part=>['us','ph'].includes(part)))return 'mdy';
  if(parts.some(part=>['gb','au','nz','ie','in','za'].includes(part)) ||
      ['da','de','fr','es','it','pt','nl','fi','no','nb','nn','pl','cs','sk','el','ro'].includes(parts[0]))return 'dmy';
  return null;
}

export function normalizePublicationDate(value,language='') {
  if(typeof value!=='string'||value.length>256)return null;
  let text=value.trim().replace(/\s+/g,' ').replace(prefix,'');
  const weekday=text.match(/^(Sunday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday),? /);
  if(weekday)text=text.slice(weekday[0].length);
  const clock=text.match(/ ([0-9]{1,2}):([0-9]{2})(?::([0-9]{2}))? (?:UTC|GMT)$/);
  if(clock) {
    if(+clock[1]>23||+clock[2]>59||+(clock[3]||0)>59)return null;
    text=text.slice(0,-clock[0].length);
  }
  const monthFirst=text.match(/^([A-Za-z]+) ([0-9]{1,2}),? ([0-9]{4})$/);
  const dayFirst=text.match(/^([0-9]{1,2}) ([A-Za-z]+) ([0-9]{4})$/);
  const textual=monthFirst||dayFirst;
  if(textual) {
    const month=months[monthFirst?textual[1]:textual[2]];if(!month)return null;
    text=textual[3]+'-'+String(month).padStart(2,'0')+'-'+String(monthFirst?textual[2]:textual[1]).padStart(2,'0');
  }
  const numeric=text.match(/^([0-9]{1,2})([.\/-])([0-9]{1,2})\2([0-9]{4})$/);
  if(numeric) {
    const order=numericOrder(language) || (+numeric[1]>12?'dmy':+numeric[3]>12?'mdy':null);
    if(!order)return null;
    const day=order==='dmy'?numeric[1]:numeric[3],month=order==='dmy'?numeric[3]:numeric[1];
    text=numeric[4]+'-'+month.padStart(2,'0')+'-'+day.padStart(2,'0');
  }
  if(clock)text+='T'+clock[1].padStart(2,'0')+':'+clock[2]+':'+(clock[3]||'00')+'Z';
  if(!/^\d{4}-\d{2}-\d{2}(?:T(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,6})?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d))?$/.test(text))return null;
  const parsed=new Date(text),day=new Date(text.slice(0,10));
  if(!Number.isFinite(parsed.getTime()) || !Number.isFinite(day.getTime()) || day.toISOString().slice(0,10)!==text.slice(0,10))return null;
  if(weekday && weekdays[day.getUTCDay()]!==weekday[1])return null;
  return text.length===10?text:parsed.toISOString();
}

const dateClass='.date,.post-date,.entry-date,.article-date,.publication-date,.published,.pubdate,.dt-published';
const explicit='[itemprop~="datePublished"],.published,.pubdate,.dt-published,.publication-date,time[pubdate]';
const foreign='blockquote,aside,nav,[role=navigation],.comments,#comments,.comment-list,[data-comments],.recommendations,.related-posts,.updates,.updated,.update,.modified,.last-modified,.last-updated,.date-modified,.dt-updated,[itemprop~="dateModified"],[itemprop~="startDate"],[itemprop~="endDate"],.event-date,.event-time';
const nonPublication=/\b(?:updated|modified|revised|copyright|last reviewed)\b|©/i;

export function scopedPublicationFields(scope) {
  const language=scope.closest('[lang]')?.getAttribute('lang')||'';
  const locale=language.length<=64 && /^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$/.test(language)?language:'';
  const headings=[...scope.querySelectorAll('h1')].filter(node=>!node.closest(foreign));
  const sections=[...scope.querySelectorAll('h2,h3,h4,h5,h6')].filter(node=>!node.closest(foreign));
  const body=[...scope.querySelectorAll('p,pre,ul,ol,table,blockquote')].filter(node=>!node.closest(foreign));
  const fields=[...scope.querySelectorAll(explicit+','+dateClass+',time[datetime],p,header,footer,header span,footer span')];
  const selected=[];const seen=new Set();
  for(const node of fields.slice(0,20000)) {
    if(node.closest(foreign))continue;
    const owner=node.closest('article,[itemprop="articleBody"],[itemscope]');
    if(owner && owner!==scope && !owner.contains(scope))continue;
    // Read short enclosing labels too: <p>Updated <time ...>...</time></p>
    // cannot become publication evidence just because datetime is parseable.
    const parent=node.parentElement;
    const context=parent && parent!==scope && ['p','span','div'].includes(parent.localName) &&
      (parent.textContent||'').length<=256 && parent.querySelectorAll('time').length<=1 &&
      !parent.querySelector('p,div,section,article,h1,h2,h3,h4,h5,h6,header,footer')?parent:node;
    const label=(context.textContent||'').replace(/\s+/g,' ').trim();
    if(nonPublication.test(label))continue;
    const text=(node.textContent||'').replace(/\s+/g,' ').trim();
    if(text.length>256)continue;
    const labelled=prefix.test(label);
    const semantic=node.matches(explicit);
    const dated=node.matches(dateClass);
    if(!semantic && !labelled && !dated && node.localName!=='time')continue;
    const raw=node.getAttribute('datetime')||node.getAttribute('content')||(labelled?label:text);
    const date=normalizePublicationDate(raw,locale);
    if(!date)continue;
    const preceding=sections.filter(heading=>heading.compareDocumentPosition(node)&4);
    if(preceding.length && /^(?:update|revision|change\s*log|comments?)\b/i.test((preceding.at(-1).textContent||'').trim()))continue;
    const region=node.closest('header,footer,.byline,.post-meta,.entry-meta,.article-meta');
    const beforeSections=preceding.length===0;
    const trailing=!body.some(block=>block!==node && !block.contains(node) &&
      !block.matches(dateClass) && !block.closest('header,footer,.byline,.post-meta,.entry-meta,.article-meta') &&
      (node.compareDocumentPosition(block)&4) && !nonPublication.test((block.textContent||'')));
    // Bare dates in article prose/event times are not publication evidence.
    if(!semantic && !labelled && !(headings.length===1 && (dated && (beforeSections||trailing||region) || node.localName==='time' && region)))continue;
    const key=node.getAttribute('datetime')||node.getAttribute('content')?node:context;
    if(seen.has(key))continue;seen.add(key);
    selected.push({raw_date:raw,date,field:'scoped-publication',ownership:'source',...(locale?{language:locale}:{})});
  }
  return {candidates:selected.slice(0,32),overflow:fields.length>20000||selected.length>32};
}
