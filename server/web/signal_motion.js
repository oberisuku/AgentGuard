// Animate the existing masked WebP. The CSS image stays visible until first paint.
let paused = false;
const tau = 2 * Math.PI;

export function mountSignal(hero) {
  if (!window.customElements || !window.ResizeObserver || !window.IntersectionObserver) return;
  if (!customElements.get('ag-ribbon')) {
    customElements.define('ag-ribbon', class extends HTMLElement {
      connectedCallback() { this.stop = start(this); }
      disconnectedCallback() { this.stop?.(); }
    });
  }
  hero.append(document.createElement('ag-ribbon'));
}

function start(host) {
  const hero = host.parentElement;
  const canvas = document.createElement('canvas');
  const source = document.createElement('canvas');
  const ctx = canvas.getContext('2d'), texture = source.getContext('2d');
  if (!ctx || !texture) return;
  const events = new AbortController();
  const options = { signal:events.signal };
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const image = new Image();
  const toggle = document.createElement('button');
  canvas.className = 'signal-ribbon';
  canvas.setAttribute('aria-hidden','true');
  toggle.type = 'button';
  toggle.className = 'signal-toggle';
  toggle.hidden = true;
  host.replaceChildren(canvas, toggle);

  let visible = false, ready = false, frame = 0, last = 0, phase = 0;
  let x = .7, y = .47, tx = x, ty = y, strength = 0, velocity = 0, near = false;
  function point(event) {
    if (paused || motion.matches || event.pointerType === 'touch' || toggle.contains(event.target)) {
      near = false;
      return;
    }
    const r = canvas.getBoundingClientRect();
    tx = (event.clientX - r.left) / r.width;
    ty = (event.clientY - r.top) / r.height;
    near = tx > .22 && tx < 1 && ty > 0 && ty < 1;
    if (strength < .01) { x = tx; y = ty; }
  }
  function leave() { near = false; }

  function paint() {
    const w = canvas.width, h = canvas.height;
    if (!w || !h) return;
    ctx.clearRect(0,0,w,h);
    // Draw adjacent integer pixel columns, changing height as well as position.
    // This opens and closes the folds instead of moving the picture as a unit.
    const radius = Math.min(.22, .48*h/w);
    for (let i = 0; i < w; i++) {
      const u = i/w;
      const d = (u-x)/radius;
      const pull = Math.abs(d)<1 ? strength * (1-d*d)**3 : 0;
      const wave = 8.5*u-phase;
      const zoom = 1 + .088*Math.sin(wave-1.3) - .15*pull;
      const drift = .037*Math.sin(wave) + .012*Math.sin(14*u+2*phase);
      const offset = h * (.47*(1-zoom) + drift + pull*(.43*(y-.47)-.035));
      ctx.setTransform(1,0,0,zoom,0,offset);
      ctx.drawImage(source,i,0,1,h,i,0,1,h);
    }
    ctx.resetTransform();
    // Tint only existing strands. Transparent gaps stay transparent.
    ctx.globalCompositeOperation = 'source-atop';
    const glint = w*(.5-.7*Math.cos(phase));
    const band = ctx.createLinearGradient(glint-.1*w,0,glint+.1*w,-.06*h);
    band.addColorStop(0,'#ffe1a000');
    band.addColorStop(.5,'#ffe1a061');
    band.addColorStop(1,'#ffe1a000');
    ctx.fillStyle = band;
    ctx.fillRect(0,0,w,h);
    if (strength>.003) {
      const light = ctx.createRadialGradient(x*w,y*h,0,x*w,y*h,w*radius);
      light.addColorStop(0,'#fff4c9');
      light.addColorStop(.46,'#ffbd6a91');
      light.addColorStop(1,'#ffb66500');
      ctx.globalAlpha = Math.min(.85,.78*strength);
      ctx.fillStyle = light;
      ctx.fillRect(0,0,w,h);
      ctx.globalAlpha = 1;
    }
    ctx.globalCompositeOperation = 'source-over';
  }

  function tick(now) {
    frame = requestAnimationFrame(tick);
    const elapsed = now-last;
    if (elapsed < (near || strength>.003 ? 15 : 32)) return;
    last = now;
    const dt = Math.min(.05,elapsed/1000);
    phase = (phase + dt*tau/6.4) % tau;
    x += (tx-x)*(1-Math.exp(-dt*17));
    y += (ty-y)*(1-Math.exp(-dt*14));
    // Closed-form damped spring; consistent release on slow and fast displays.
    const target = near ? 1 : 0;
    const gap = strength-target, v = (velocity+10*gap)/12;
    const c = Math.cos(12*dt), s = Math.sin(12*dt), decay = Math.exp(-10*dt);
    strength = target + decay*(gap*c+v*s);
    velocity = decay*(velocity*c-(12*gap+10*v)*s);
    paint();
  }
  function resize() {
    if (!ready || motion.matches || !visible || events.signal.aborted) return;
    const r = canvas.getBoundingClientRect();
    const scale = Math.min(2,Math.max(1.5,devicePixelRatio),1280/r.width,720/r.height);
    const w = Math.round(r.width*scale), h = Math.round(r.height*scale);
    if (!w || !h) return;
    if (source.width!==w || source.height!==h || !hero.classList.contains('signal-ready')) {
      source.width = canvas.width = w;
      source.height = canvas.height = h;
      texture.imageSmoothingQuality = 'high';
      texture.drawImage(image,0,0,w,h);
      paint();
      hero.classList.add('signal-ready');
    }
  }
  function sync() {
    if (events.signal.aborted) return;
    cancelAnimationFrame(frame);
    toggle.hidden = !ready || motion.matches;
    toggle.title = paused ? '播放曲线动效' : '暂停曲线动效';
    toggle.setAttribute('aria-label',toggle.title);
    toggle.classList.toggle('is-paused',paused);
    if (motion.matches) hero.classList.remove('signal-ready');
    if (toggle.hidden || !visible || document.hidden) {
      near = false;
      strength = velocity = 0;
      return;
    }
    resize();
    if (!paused) {
      last = performance.now();
      frame = requestAnimationFrame(tick);
    }
  }
  const viewport = new IntersectionObserver(([entry])=>{ visible=entry.isIntersecting; sync(); });
  const size = new ResizeObserver(resize);
  viewport.observe(hero);
  size.observe(canvas);
  toggle.addEventListener('click',()=>{ paused=!paused; leave(); sync(); },options);
  hero.addEventListener('pointermove',point,options);
  hero.addEventListener('pointerleave',leave,options);
  hero.addEventListener('pointercancel',leave,options);
  motion.addEventListener('change',sync,options);
  document.addEventListener('visibilitychange',sync,options);
  image.addEventListener('load',()=>{ ready=true; sync(); },options);
  function load() {
    const bg = getComputedStyle(hero,'::before').backgroundImage;
    const match = /^url\(["']?(data:image\/webp;base64,[\w+/=]+)["']?\)$/.exec(bg);
    if (match) image.src = match[1];
  }
  const sheet = document.getElementById('ag-signal-style');
  if (sheet && !sheet.sheet) sheet.addEventListener('load',load,{once:true,...options});
  else load();
  return () => {
    events.abort();
    cancelAnimationFrame(frame);
    viewport.disconnect();
    size.disconnect();
    hero.classList.remove('signal-ready');
    host.replaceChildren();
  };
}
