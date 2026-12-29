(() => {
  const all = selector => Array.from(document.querySelectorAll(selector));
  const one = selector => document.querySelector(selector);
  const pages = all('main > .page');
  const links = all('.rail nav a');
  const menu = one('.menu');
  const rail = one('.rail');
  const motion = matchMedia('(prefers-reduced-motion: no-preference)');
  const internal = all('a[href^="#"]');
  let current;

  function toggleMenu(open) {
    if (String(open)===menu.getAttribute('aria-expanded')) return;
    menu.setAttribute('aria-expanded',String(open));
    menu.textContent=open ? 'Close' : 'Menu';
  }
  menu.addEventListener('click',()=>toggleMenu(menu.getAttribute('aria-expanded')!=='true'));
  document.addEventListener('keydown',event=>{
    if (event.key==='Escape' && menu.getAttribute('aria-expanded')==='true') {
      toggleMenu(false);
      menu.focus();
    }
  });
  const dismiss=event=>{if(!rail.contains(event.target))toggleMenu(false)};
  document.addEventListener('focusin',dismiss);
  document.addEventListener('click',dismiss);

  // The native name group handles script-free use. With scripting, allow
  // the outgoing panel to finish sliding closed as its neighbour opens.
  const panels=all('#creativity details[name="art-sections"]');
  const closingSlides=new WeakMap();
  let pinFrame;
  function collapse(panel) {
    closingSlides.delete(panel);
    panel.open=false;
    panel.classList.remove('closing');
    panel.querySelector('.fold').inert=false;
  }
  function closePanel(panel,animate) {
    if(!animate) return collapse(panel);
    if(panel.classList.contains('closing')) return;
    const fold=panel.querySelector('.fold');
    panel.classList.add('closing');
    fold.inert=true;
    const slide=fold.getAnimations().find(a=>a.transitionProperty==='grid-template-rows');
    if(!slide) return collapse(panel);
    closingSlides.set(panel,slide);
    const finish=()=>{
      if(closingSlides.get(panel)===slide) collapse(panel);
    };
    slide.finished.then(finish,finish);
  }
  function openPanel(panel,animate=false) {
    cancelAnimationFrame(pinFrame);
    const others=panels.filter(other=>other!==panel && other.open);
    const preceding=others.filter(other=>other.compareDocumentPosition(panel) & Node.DOCUMENT_POSITION_FOLLOWING);
    const margin=Math.min(panel.getBoundingClientRect().top,parseFloat(getComputedStyle(panel).scrollMarginTop)||0);
    others.forEach(other=>closePanel(other,animate));
    const fold=panel.querySelector('.fold');
    closingSlides.delete(panel);
    if(animate && !panel.open) {
      panel.classList.add('closing');
      panel.open=true;
      fold.getBoundingClientRect();
    }
    panel.open=true;
    panel.classList.remove('closing');
    fold.inert=false;

    // If an earlier row shrinks above the viewport, keep the chosen heading
    // on screen. Never scroll to another page or create a history entry.
    if(!preceding.length || margin<0) return;
    const keepInView=()=>{
      if(!panel.open || panel.classList.contains('closing') || !panel.getClientRects().length) return;
      const delta=panel.getBoundingClientRect().top-margin;
      if(delta<-.5) window.scrollBy({top:delta,behavior:'instant'});
      if(preceding.some(other=>closingSlides.has(other))) pinFrame=requestAnimationFrame(keepInView);
    };
    keepInView();
  }

  motion.addEventListener('change',()=>{
    if(!motion.matches) all('details.closing').forEach(collapse);
  });
  for(const panel of panels) {
    panel.removeAttribute('name');
    const summary=panel.querySelector('summary');
    const fold=panel.querySelector('.fold');
    summary.addEventListener('pointerdown',()=>{
      for(const image of fold.querySelectorAll('img')) image.loading='eager';
    },{once:true});
    summary.addEventListener('click',event=>{
      if(event.defaultPrevented) return;
      event.preventDefault();
      const animate=motion.matches && !!fold.getAnimations;
      const opening=!panel.open || panel.classList.contains('closing');
      if(opening) openPanel(panel,animate);
      else closePanel(panel,animate);
      // Keep a direct link accurate when switching works from a bookmarked entry.
      if(panels.some(item=>location.hash==='#'+item.id)) {
        history.replaceState(history.state,'',opening ? '#'+panel.id : '#creativity');
      }
    });
  }

  // Change the page and place its anchor together, between the two snapshots.
  // This avoids animating a scroll through all the content above the destination.
  let navigation;
  function navigate(hash,saved=null,fromContent=false) {
    navigation?.skipTransition();
    navigation=null;
    const target=document.getElementById(hash.slice(1));
    const crossPage=target?.closest('.page')!==current;
    const returning=saved && internal[saved.from]?.closest('main');
    if((fromContent || returning) && crossPage && motion.matches && document.startViewTransition) {
      const transition=document.startViewTransition(()=>{
        if(location.hash===hash) show(hash,false,saved,true);
      });
      navigation=transition;
      transition.finished.then(()=>{
        if(navigation===transition) navigation=null;
      });
    } else {
      show(hash,false,saved);
    }
  }

  function show(hash,initial=false,saved=null,transitioning=false) {
    const dest=document.getElementById(hash.slice(1));
    const page=dest?.closest('.page') || one('#about');
    const target=page.contains(dest) ? dest : page;
    const samePage=current===page;
    current=page;
    toggleMenu(false);
    for(const el of pages) el.hidden=el!==page;
    const active=links.find(link=>link.hash==='#'+page.id);
    for(const link of links) {
      if(link===active) link.setAttribute('aria-current','page');
      else link.removeAttribute('aria-current');
    }
    document.title=page.id==='about' ? 'Yumeng Hou' : active.textContent+' · Yumeng Hou';
    if(panels.includes(target)) openPanel(target);
    if(saved && Number.isFinite(saved.y)) {
      const item=internal[saved.from];
      const origin=item?.getClientRects().length ? item : page;
      origin.focus({preventScroll:true});
      window.scrollTo(0,saved.y);
    } else {
      if(!initial || target!==page) {
        const focus=target.matches('details') ? target.querySelector('summary') : target;
        if(!focus.hasAttribute('tabindex') && !focus.matches('summary'))focus.tabIndex=-1;
        focus.focus({preventScroll:true});
      }
      const behavior=samePage && motion.matches && !initial ? 'smooth' : 'instant';
      if(target===page || target.id==='biography') window.scrollTo({top:0,behavior});
      else target.scrollIntoView({block:'start',behavior});
    }
    if(!transitioning && !initial && !samePage && motion.matches) {
      page.animate([{opacity:.35,transform:'translateY(9px)'},{opacity:1,transform:'none'}],
        {duration:260,easing:'cubic-bezier(.2,.65,.3,1)'});
    }
  }

  document.body.classList.add('enhanced');
  if('scrollRestoration' in history)history.scrollRestoration='manual';
  document.addEventListener('click',event=>{
    const link=event.target.closest('a[href^="#"]');
    if(!link || event.button!==0 || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey || event.defaultPrevented)return;
    if(!document.getElementById(link.hash.slice(1)))return;
    event.preventDefault();
    if(location.hash!==link.hash) {
      history.replaceState({y:window.scrollY,from:internal.indexOf(link)},'');
      history.pushState(null,'',link.hash);
    }
    navigate(link.hash,null,!!link.closest('main'));
  });
  window.addEventListener('popstate',event=>navigate(location.hash,event.state,true));
  show(location.hash,true);

  const viewer=one('dialog');
  if(!viewer.showModal)return;
  const stage=one('.stage'), zoom=one('.zoom'), image=new Image();
  stage.append(image);
  function enlarge(on) {
    stage.classList.toggle('zoomed',on);
    zoom.textContent=on?'Fit image':'Zoom in';
    stage.scrollLeft=(stage.scrollWidth-stage.clientWidth)/2;
    stage.scrollTop=(stage.scrollHeight-stage.clientHeight)/2;
  }
  image.onload=()=>{zoom.hidden=image.naturalWidth<=image.clientWidth};
  all('a[data-enlarge], .work-gallery a.image').forEach(link=>{
    link.setAttribute('aria-haspopup','dialog');
    link.addEventListener('click',event=>{
      if(event.button || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey)return;
      event.preventDefault();
      zoom.hidden=true;
      image.alt=link.querySelector('img').alt;
      viewer.showModal();
      enlarge(false);
      image.src=link.href;
    });
  });
  zoom.onclick=()=>{enlarge(!stage.classList.contains('zoomed'));stage.focus()};
  one('.close').onclick=()=>viewer.close();
  viewer.onclick=e=>{if(e.target===viewer||e.target===stage)viewer.close()};
  viewer.addEventListener('close',()=>image.removeAttribute('src'));
})();
