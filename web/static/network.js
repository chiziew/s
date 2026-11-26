/* Particle network with cursor interaction */
(function () {
  const canvas = document.getElementById("net-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  let w = 0, h = 0, particles = [], raf = 0;
  const mouse = { x: -9999, y: -9999, active: false };
  const DPR = Math.min(window.devicePixelRatio || 1, 2);
  const COUNT = window.matchMedia("(max-width: 800px)").matches ? 40 : 80;
  const LINK = 130;
  const SPEED = 0.4;
  const MOUSE_RADIUS = 120;

  function resize() {
    w = window.innerWidth;
    h = window.innerHeight;
    canvas.width = Math.floor(w * DPR);
    canvas.height = Math.floor(h * DPR);
    canvas.style.width = w + "px";
    canvas.style.height = h + "px";
    ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
  }

  function spawn() {
    particles = [];
    for (let i = 0; i < COUNT; i++) {
      particles.push({
        x: Math.random() * w,
        y: Math.random() * h,
        vx: (Math.random() - 0.5) * SPEED,
        vy: (Math.random() - 0.5) * SPEED,
        r: 1.1 + Math.random() * 1.6,
      });
    }
  }

  function step() {
    ctx.clearRect(0, 0, w, h);

    for (const p of particles) {
      // Cursor force: attract gently, stronger when close
      if (mouse.active) {
        const dx = mouse.x - p.x;
        const dy = mouse.y - p.y;
        const dist = Math.hypot(dx, dy) || 1;
        if (dist < MOUSE_RADIUS) {
          const force = (1 - dist / MOUSE_RADIUS) * 0.028;
          p.vx += (dx / dist) * force;
          p.vy += (dy / dist) * force;
        }
      }

      // mild damping + speed clamp
      p.vx *= 0.99;
      p.vy *= 0.99;
      const sp = Math.hypot(p.vx, p.vy);
      if (sp > 1.6) {
        p.vx = (p.vx / sp) * 1.6;
        p.vy = (p.vy / sp) * 1.6;
      }
      // keep some base drift
      if (sp < 0.08) {
        p.vx += (Math.random() - 0.5) * 0.05;
        p.vy += (Math.random() - 0.5) * 0.05;
      }

      p.x += p.vx;
      p.y += p.vy;
      if (p.x < 0) { p.x = 0; p.vx *= -1; }
      if (p.x > w) { p.x = w; p.vx *= -1; }
      if (p.y < 0) { p.y = 0; p.vy *= -1; }
      if (p.y > h) { p.y = h; p.vy *= -1; }
    }

    // links between particles
    for (let i = 0; i < particles.length; i++) {
      const a = particles[i];
      for (let j = i + 1; j < particles.length; j++) {
        const b = particles[j];
        const dx = a.x - b.x;
        const dy = a.y - b.y;
        const d = Math.hypot(dx, dy);
        if (d < LINK) {
          const alpha = (1 - d / LINK) * 0.38;
          ctx.strokeStyle = `rgba(167, 139, 250, ${alpha})`;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          ctx.lineTo(b.x, b.y);
          ctx.stroke();
        }
      }
      // links to cursor
      if (mouse.active) {
        const dx = a.x - mouse.x;
        const dy = a.y - mouse.y;
        const d = Math.hypot(dx, dy);
        if (d < MOUSE_RADIUS) {
          const alpha = (1 - d / MOUSE_RADIUS) * 0.55;
          ctx.strokeStyle = `rgba(196, 181, 253, ${alpha})`;
          ctx.lineWidth = 1.2;
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          ctx.lineTo(mouse.x, mouse.y);
          ctx.stroke();
        }
      }
    }

    for (const p of particles) {
      const g = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, p.r * 3.2);
      g.addColorStop(0, "rgba(196, 181, 253, 0.95)");
      g.addColorStop(1, "rgba(139, 92, 246, 0)");
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.r * 3.2, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "rgba(232, 224, 255, 0.95)";
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
      ctx.fill();
    }

    // cursor glow
    if (mouse.active) {
      const g = ctx.createRadialGradient(mouse.x, mouse.y, 0, mouse.x, mouse.y, 22);
      g.addColorStop(0, "rgba(167, 139, 250, 0.08)");
      g.addColorStop(1, "rgba(167, 139, 250, 0)");
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(mouse.x, mouse.y, 22, 0, Math.PI * 2);
      ctx.fill();
    }

    raf = requestAnimationFrame(step);
  }

  function start() {
    resize();
    spawn();
    cancelAnimationFrame(raf);
    step();
  }

  window.addEventListener("mousemove", (e) => {
    mouse.x = e.clientX;
    mouse.y = e.clientY;
    mouse.active = true;
  });
  window.addEventListener("mouseleave", () => { mouse.active = false; });
  window.addEventListener("touchmove", (e) => {
    const t = e.touches[0];
    if (!t) return;
    mouse.x = t.clientX;
    mouse.y = t.clientY;
    mouse.active = true;
  }, { passive: true });
  window.addEventListener("touchend", () => { mouse.active = false; });
  window.addEventListener("resize", () => { resize(); spawn(); });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) cancelAnimationFrame(raf);
    else step();
  });
  start();
})();
