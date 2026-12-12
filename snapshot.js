/* Vendored from browser-use/jev-ultrafast snapshot.js blob cf748375.
   MIT. Open-shadow walk added. */
(() => {
  if (!document.body) return null;
  const cache = window.__jevFast ||= {ids:new WeakMap(), nodes:new Map(), next:1};
  const identity = e => {
    if (!cache.ids.has(e)) cache.ids.set(e,cache.next++);
    const id=cache.ids.get(e); cache.nodes.set(id,e); return id;
  };
  for (const [id,e] of cache.nodes) if (!e.isConnected) cache.nodes.delete(id);
  const safe = e => !['password','file','hidden'].includes(e.type);
  const visible = e => !e.closest('[aria-hidden="true"],[inert]') &&
    e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true});
  const name = (e,seen=new Set()) => {
    if (!e || seen.has(e)) return '';
    seen.add(e);
    const referenced=(e.getAttribute('aria-labelledby')||'').split(/\s+/)
      .map(id=>name(document.getElementById(id),seen)).filter(Boolean).join(' ');
    return referenced || e.getAttribute('aria-label') ||
      [...(e.labels||[])].map(l=>name(l,seen)).filter(Boolean).join(' ') ||
      (['button','submit','reset'].includes(e.type) ? e.value : '') || e.getAttribute('alt') ||
      (e.tagName==='INPUT' ? '' : [...e.childNodes].map(n=>n.nodeType===3 ? n.textContent :
        n.nodeType===1 && n.getAttribute('aria-hidden')!=='true' ? name(n,seen) : '').join(' ').trim()) ||
      e.getAttribute('title') || e.getAttribute('placeholder') || '';
  };
  const roles=['button','link','checkbox','radio','switch','tab','menuitem','menuitemradio',
    'option','gridcell','combobox','textbox','searchbox','spinbutton'];
  const selector='a[href],button,input,textarea,select,summary,[contenteditable="true"],'+
    roles.map(role=>'[role="'+role+'"]').join(',');
  const role = e => {
    const explicit=e.getAttribute('role');
    if (roles.includes(explicit)) return explicit;
    if (e.tagName==='BUTTON' || e.tagName==='SUMMARY') return 'button';
    if (e.tagName==='A') return 'link';
    if (e.tagName==='SELECT') return 'combobox';
    if (e.tagName==='TEXTAREA' || e.isContentEditable) return 'textbox';
    if (e.tagName==='INPUT') {
      if (['checkbox','radio'].includes(e.type)) return e.type;
      if (['button','submit','reset','image'].includes(e.type)) return 'button';
      if (e.type==='search') return 'searchbox';
      if (e.type==='number') return 'spinbutton';
      if (['text','email','url','tel'].includes(e.type)) return 'textbox';
    }
    return null;
  };
  cache.pageKey=()=>[performance.timeOrigin,location.href,scrollX,scrollY,innerWidth,innerHeight,
    [...document.querySelectorAll('input,textarea,select')].filter(safe)
      .map(e=>[identity(e),e.value,e.checked,e.selectedIndex,e.disabled,e.readOnly])];
  cache.guard=e=>{
    if (!e?.isConnected || !visible(e)) return null;
    const scope=e.closest('form,dialog,[role="dialog"],article,li,tr,[role="row"]') || e.parentElement;
    return [identity(e),role(e),name(e),e.value??null,e.checked??null,e.selectedIndex??null,
      e.readOnly??null,e.matches(':disabled'),e.getAttribute('aria-disabled'),
      e.getAttribute('aria-expanded'),e.getAttribute('aria-checked'),e.getAttribute('aria-selected'),
      e.getAttribute('aria-current'),e.getAttribute('aria-pressed'),e.getAttribute('data-state'),
      e.getAttribute('href'),scope?.innerText?.slice(0,6000)||''];
  };
  const actions=[];
  const shadowRoots=[];
  // The decider had no way to tell an open editor from a closed one,
  // so "open it first" stayed a reasonable pick on every tick. Walk
  // out of any shadow root so a focused field inside one still reads
  // as focused rather than as its host.
  let active=document.activeElement;
  while (active && active.shadowRoot && active.shadowRoot.activeElement)
    active=active.shadowRoot.activeElement;
  // What is out there but out of reach. The filter below discards any
  // element whose centre is off-screen, so a control the goal needs was
  // not merely unclickable -- it was absent from the payload, and no
  // instruction to scroll could say what scrolling would find.
  const hiddenNames=[]; let hiddenCount=0;
  const collect = root => {
    for (const e of root.querySelectorAll(selector)) {
      if (!safe(e) || !visible(e) || e.matches(':disabled') || e.closest('[aria-disabled="true"]')) continue;
    const r=e.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2, rname=role(e);
    if (!rname || r.width<=0 || r.height<=0) continue;
    if (x<0 || y<0 || x>=innerWidth || y>=innerHeight) {
      // Named, not offered: it still cannot be clicked from here, and the
      // only honest way to reach it is to scroll to it.
      hiddenCount++;
      if (hiddenNames.length<15) {
        const said=name(e)||rname;
        if (said) hiddenNames.push({label:said.slice(0,60),
          where: y>=innerHeight?'below':(y<0?'above':'side')});
      }
      continue;
    }
    if (rname==='gridcell' && e.querySelector('button,[role="button"]')) continue;
    const focused=active!==null&&(e===active||(e.contains&&e.contains(active)));
    // Which row this control belongs to. A grid sends one action per cell,
    // and a cell with no accessible name is labelled with its ROLE -- so
    // fifty rows arrive as fifty actions all called "textbox", told apart
    // only by a pixel rect. The row's data was in the page text and the
    // control was in the action list, and nothing joined them.
    // Walk up to the nearest ancestor that actually says something. Not a
    // tag list: real apps ship divs, and tr/li covers the one shape they
    // have mostly stopped using. Never BODY or MAIN -- that is the whole
    // page, which the decider already has as page.text.
    let holder=e.parentElement, context='', hops=0;
    while (holder && hops<6 && !['BODY','HTML','MAIN'].includes(holder.tagName)) {
      const said=(holder.innerText||'').replace(/\s+/g,' ').trim();
      if (said) {
        // Joined from the text nodes, not innerText: two adjacent inline
        // spans render with no separator, so "Widget A" and "EU-WEST"
        // arrive as "Widget AEU-WEST" and read as one token.
        if (said.length<=200) {
          const parts=[], walk=document.createTreeWalker(holder,NodeFilter.SHOW_TEXT);
          let n; while ((n=walk.nextNode())) {
            const t=(n.nodeValue||'').replace(/\s+/g,' ').trim();
            if (t) parts.push(t);
          }
          context=parts.join(' ').slice(0,140);
        }
        break;
      }
      holder=holder.parentElement; hops++;
    }
    const base={node:identity(e),role:rname,label:name(e)||rname,
      rect:{x:r.x,y:r.y,w:r.width,h:r.height}};
    if (focused) base.focused=true;
    if (context) base.context=context;
    // Which one is active. aria-current marks the live nav item or step,
    // aria-pressed a toggle, and data-state is what a Radix/shadcn
    // component ships -- so "which region is chosen" and "is this Plan or
    // Flex" were invisible both to the decider picking the next action and
    // to the judge deciding whether it worked.
    for (const key of ['checked','selected','expanded','current','pressed']) {
      const value=e.getAttribute('aria-'+key);
      if (value!==null) base[key]=value;
    }
    const marked=e.getAttribute('data-state');
    if (marked!==null) base.state=marked;
    if (['checkbox','radio'].includes(e.type)) base.checked=String(e.checked);
    if (e.tagName==='SELECT') {
      for (const o of e.options) if (!o.selected && !o.disabled && !o.closest('optgroup[disabled]'))
        actions.push({...base,kind:'select',value:o.value,
          current_value:[...e.selectedOptions].map(o=>o.label).join(', '),label:base.label+' → '+o.label});
    } else {
      const editable=!e.readOnly && e.getAttribute('aria-readonly')!=='true' &&
        (['textbox','searchbox','spinbutton'].includes(rname) ||
          (rname==='combobox' && ['INPUT','TEXTAREA'].includes(e.tagName)));
      const value='value' in e ? String(e.value) :
        e.isContentEditable || rname==='combobox' ? e.innerText.trim() : '';
      actions.push({...base,kind:editable?'fill':'click',value});
      // Not when it is already open: that twin is what the decider kept
      // picking instead of typing. It stays for a closed field, where a
      // click genuinely is the way in.
      if (editable && !focused)
        actions.push({...base,kind:'click',value,label:'Open '+base.label});
    }
    }
    for (const e of root.querySelectorAll('*')) {
      if (e.shadowRoot) {
        shadowRoots.push(e.shadowRoot);
        collect(e.shadowRoot);
      }
    }
  };
  collect(document);
  const words=[];
  const range=document.createRange(); let length=0;
  const walkText = root => {
    const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
    let node;
    while ((node=walker.nextNode()) && length<6000) {
      const value=node.textContent.trim(), parent=node.parentElement;
      if (!value || !parent || parent.closest('script,style,noscript,template') || !visible(parent)) continue;
      range.selectNodeContents(node); const r=range.getBoundingClientRect();
      if (r.width>0 && r.height>0 && r.bottom>0 && r.top<innerHeight && r.right>0 && r.left<innerWidth) {
        words.push(value); length+=value.length;
      }
    }
  };
  walkText(document.body);
  for (const root of shadowRoots) walkText(root);
  const text=words.join('\n').slice(0,6000), height=document.documentElement.scrollHeight;
  const page_key=cache.pageKey(), guards={};
  for (const a of actions) if (!(a.node in guards)) guards[a.node]=cache.guard(cache.nodes.get(a.node));
  // Compare meaning and identity. Geometry is always resolved and hit-tested just before input.
  const semantics=actions.map(({rect,...action})=>action);
  const marker=[performance.timeOrigin,location.href,scrollX,scrollY,innerWidth,innerHeight,
    document.title,text,semantics,page_key[6]];
  const omitted_actions=Math.max(0,actions.length-250);
  actions.splice(250);
  actions.forEach((a,i)=>a.id='e'+(i+1));
  if (scrollY+innerHeight<height-2) actions.push({id:'scroll_down',kind:'scroll',label:'Scroll down',delta:560});
  if (scrollY>0) actions.push({id:'scroll_up',kind:'scroll',label:'Scroll up',delta:-560});
  actions.push({id:'wait',kind:'wait',label:'Wait for the page to update'});
  const hidden=hiddenCount?{count:hiddenCount,items:hiddenNames}:null;
  return {url:location.href,title:document.title,w:innerWidth,h:innerHeight,text,
    ...(hidden?{hidden}:{}),
    scroll:{y:scrollY,height},actions,marker,page_key,guards,omitted_actions};
})()
