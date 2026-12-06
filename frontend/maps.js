const mapColors={ready:'ready',monitoring:'monitoring',stale:'stale',missing:'missing',assigned:'assigned',collected:'collected'};
export function renderMap(bins,onSelect){
  const target=document.querySelector('#map-pins');target.replaceChildren();
  for(const bin of bins){const pin=document.createElement('button');pin.className=`map-pin ${mapColors[bin.status]||'missing'}`;pin.style.left=bin.x+'%';pin.style.top=bin.y+'%';pin.textContent=bin.fill===null?'?':bin.fill;pin.setAttribute('aria-label',`${bin.id}, ${bin.location}, ${bin.fill===null?'no reading':bin.fill+'% full'}, ${bin.status}`);pin.title=`${bin.id} · ${bin.location}`;pin.addEventListener('click',()=>onSelect(bin.id));target.append(pin);}
}
