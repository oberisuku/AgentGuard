// Login only. Two bundles of threads share a locally deformed, damped mesh.
// No events are captured from the form; only the pointer position is used.
export function mountThreads(host) {
  const canvas = document.createElement('canvas');
  canvas.className = 'ag-threads';
  canvas.setAttribute('aria-hidden', 'true');
  const ctx = canvas.getContext('2d');
  if (!ctx) return () => {};
  host.prepend(canvas);
  const orbit = host.querySelector('#ag-orbit-login');
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const events = new AbortController();
  const options = {signal: events.signal, passive: true};
  const clamp = (n, max) => Math.max(-max, Math.min(n, max));
  let width, height, dpr, small, rows, raf = 0, last = 0;
  let x = 0, y = 0, dragX = 0, dragY = 0, tracking = false;
  let tiltX = 0, tiltY = 0, shine = 0, radius;

  // Each knot describes the centre and signed half-width. Passing through
  // zero twists the ribbon without changing the order of the strokes.
  const desktop = [
    [[.185,.079],[.139,.033],[.178,-.032],[.273,-.054],[.425,.017],[.456,.064],[.379,.01],[.215,-.058],[.174,.096]],
    [[.645,-.089],[.785,.017],[.864,.048],[.816,.01],[.654,-.071],[.489,-.034],[.463,.041],[.617,.017],[.552,-.111]]
  ];
  const compact = [
    [[.196,.059],[.127,.016],[.131,-.026],[.193,-.041],[.158,.039]],
    [[.831,.061],[.903,.032],[.902,-.014],[.833,-.05],[.709,.008]]
  ];
  function curve(knots, pos, t) {
    const s = pos * (knots.length - 1), i = Math.floor(s), f = s - i;
    const get = j => {const k = knots[Math.max(0, Math.min(knots.length - 1, j))];return k[0]+k[1]*t};
    const a = get(i-1), b = get(i), c = get(i+1), d = get(i+2);
    return b + .5*f*((c-a)+f*((2*a-5*b+4*c-d)+f*(3*b-a-3*c+d)));
  }
  function layout() {
    const rect = host.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    width = rect.width; height = rect.height; small = width <= 900;
    radius = Math.min(250, Math.max(135, width * .166));
    dpr = Math.min(2, devicePixelRatio || 1, Math.sqrt(4800000/(width*height)));
    canvas.width = Math.round(width*dpr); canvas.height = Math.round(height*dpr);
    ctx.setTransform(dpr,0,0,dpr,0,0);
    const strands = small ? 13 : 21, steps = Math.min(180,Math.ceil(width / 11));
    rows = [];
    for (const [index, knots] of (small ? compact : desktop).entries()) {
      for (let l=0; l<strands; l++) {
        const t = 2*l/(strands-1)-1, points = [];
        for (let j=-4; j<=steps+4; j++) {
          const u = j/steps;
          const v = curve(knots, Math.max(0,Math.min(1,u)), t);
          const wave = Math.sin(11*u + t*2.6 + 1.8*index) * (1-t*t) * .014;
          points.push({x:u*width,y:(v+wave)*height, dx:0,dy:0,vx:0,vy:0});
        }
        const highlight = (l+index*3)%7===0;
        const paint = ctx.createLinearGradient(0,0,width,0);
        const stops = small ? [[0,.65],[.4,.25],[.74,.45],[1,.75]] :
          [[0,.63],[.14,.31],[.26,.21],[.39,.52],[.53,.82],[.73,.28],[.89,.79],[1,.89]];
        for (const [offset, alpha] of stops) {
          const rgb = highlight ? '255,163,89' : t > .34 ? '255,128,46' : '255,85,19';
          paint.addColorStop(offset,'rgba('+rgb+','+alpha*(highlight ? .83 : .46+.12*Math.cos(4*t))+')');
        }
        rows.push({points,paint,weight:highlight ? .94 : .68});
      }
    }
    reset();
  }
  function draw() {
    ctx.clearRect(0,0,width,height);
    const light = shine > .008 && ctx.createRadialGradient(x,y,0,x,y,radius*.88);
    if (light) {
      light.addColorStop(0,'rgba(255,210,150,'+shine*.96+')');
      light.addColorStop(.38,'rgba(255,126,41,'+shine*.47+')');
      light.addColorStop(1,'rgba(255,90,18,0)');
    }
    for (const {points,paint,weight} of rows) {
      ctx.beginPath();
      let px = points[0].x, py = points[0].y, near = false;
      ctx.moveTo(px,py);
      for (const p of points) {
        const ax = p.x+p.dx, ay = p.y+p.dy;
        ctx.quadraticCurveTo(px,py,(px+ax)/2,(py+ay)/2);
        if (light && Math.abs(x-ax)<radius && Math.abs(y-ay)<radius) near = true;
        px=ax; py=ay;
      }
      ctx.strokeStyle=paint; ctx.lineWidth=weight; ctx.stroke();
      if (near) {ctx.strokeStyle=light;ctx.stroke()}
    }
  }
  function schedule() {
    if (!raf && !document.hidden && !reduce.matches) raf=requestAnimationFrame(step);
  }
  function step(time) {
    raf=0;
    const dt = last ? Math.min(2,Math.max(.12,(time-last)/16.67)) : 1;
    last=time;
    let unsettled=false;
    const ease=1-Math.pow(.86,dt);
    const tx=tracking ? x/width*2-1 : 0, ty=tracking ? y/height*2-1 : 0;
    tiltX+=(tx-tiltX)*ease; tiltY+=(ty-tiltY)*ease;
    shine+=(Number(tracking)-shine)*ease;
    if (!small) {
      orbit.style.setProperty('--ax',tiltX.toFixed(4));
      orbit.style.setProperty('--ay',tiltY.toFixed(4));
    }
    // Integrate at most one 60 Hz step at a time, including on slower screens.
    const substeps=Math.ceil(dt), delta=dt/substeps, damping=Math.pow(.78,delta);
    for (const row of rows) for (const p of row.points) {
      const rx=x-p.x, ry=y-p.y, d=(rx*rx+ry*ry)/(radius*radius);
      const influence=tracking && d<1 ? (1-d)**2 : 0;
      if (!influence && !p.dx && !p.dy) continue;
      const goalX=influence*(rx*.13+dragX*.25);
      const goalY=influence*(ry*.71+dragY*.96-dragX*.32);
      for(let i=0;i<substeps;i++) {
        p.vx=(p.vx+(goalX-p.dx)*.08*delta)*damping;
        p.vy=(p.vy+(goalY-p.dy)*.08*delta)*damping;
        p.dx+=p.vx*delta; p.dy+=p.vy*delta;
      }
      if (Math.abs(p.dx-goalX)+Math.abs(p.dy-goalY)+Math.abs(p.vx)+Math.abs(p.vy)>.06) unsettled=true;
      else {p.dx=goalX;p.dy=goalY;p.vx=p.vy=0}
    }
    dragX*=Math.pow(.84,dt); dragY*=Math.pow(.84,dt);
    draw();
    if (unsettled || Math.abs(tx-tiltX)+Math.abs(ty-tiltY)+Math.abs(Number(tracking)-shine)>.002) schedule();
    else last=0;
  }
  function move(e) {
    if (e.pointerType==='touch' || reduce.matches || !rows || document.hidden) return;
    const {left,top}=host.getBoundingClientRect();
    const u=e.clientX-left, v=e.clientY-top;
    if (tracking) {dragX=clamp(dragX+u-x,72);dragY=clamp(dragY+v-y,86)}
    x=u; y=v; tracking=true; schedule();
  }
  function leave(){tracking=false;dragX=dragY=0;schedule()}
  function reset() {
    cancelAnimationFrame(raf); raf=last=tiltX=tiltY=dragX=dragY=shine=0; tracking=false;
    orbit.style.removeProperty('--ax');orbit.style.removeProperty('--ay');
    if (!rows) return;
    for(const row of rows) for(const p of row.points) p.dx=p.dy=p.vx=p.vy=0;
    draw();
  }
  const observer=new ResizeObserver(layout);
  observer.observe(host);
  host.addEventListener('pointermove',move,options);
  host.addEventListener('pointerleave',leave,options);
  host.addEventListener('pointercancel',leave,options);
  window.addEventListener('blur',leave,options);
  reduce.addEventListener('change',reset,options);
  document.addEventListener('visibilitychange',reset,options);
  return () => {
    events.abort();observer.disconnect();cancelAnimationFrame(raf);
    orbit.style.removeProperty('--ax');orbit.style.removeProperty('--ay');canvas.remove();
  };
}
