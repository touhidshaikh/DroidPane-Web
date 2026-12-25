// The two screens show one desktop, as with DroidPane: the monitor covers x 0..1280, the tablet continues
// from 1280. Every window is drawn on both, so it slides across the edge between them.
{
  const $ = (id) => document.getElementById(id);
  const desk = $("desk"), ink = $("ink"), ctx = ink.getContext("2d"), say = $("say"), plug = $("plug");
  const W = 1280, H = 800, TW = 860, TH = 537, WW = 470; // WW: width of a window
  const screens = [{ el: $("s0"), x0: 0, w: W }, { el: $("s1"), x0: W, w: TW }];
  const photo = `<svg viewBox="0 0 330 210"><rect width="330" height="210" fill="#ffb38a"/><circle cx="236" cy="74" r="30" fill="#fff1c9"/><path d="M0 150 70 66l52 58 42-40 74 78 40-34 52 40v42H0Z" fill="#8a5fc0"/><path d="M0 172q80-34 170-8t160-10v56H0Z" fill="#3b3f97"/><path d="M0 194q90-22 180-4t150-6v26H0Z" fill="#1c2460"/></svg>`;
  const wins = [
    { name: "Holiday photo", body: photo, x: 700, y: 330, h: 363 },
    { name: "Notes", body: "<p>Sketch ideas<br>Paint the sunset<br>Send to Mum</p>", x: 110, y: 90, h: 226 },
  ];
  let on = true, moved = false;
  for (const w of wins) {
    w.home = [w.x, w.y];
    w.els = screens.map((s, i) => {
      const e = document.createElement("div");
      e.className = "win";
      e.innerHTML = `<b>${w.name}</b>${w.body}`;
      const bar = e.firstChild;
      if (i === 0) { bar.tabIndex = 0; bar.setAttribute("aria-label", `${w.name} window: move it with the arrow keys`); }
      else e.setAttribute("aria-hidden", "true");
      bar.onpointerdown = (ev) => {
        ev.preventDefault();
        bar.setPointerCapture(ev.pointerId);
        const k = s.w / s.el.clientWidth, from = [ev.clientX, ev.clientY, w.x, w.y];
        wins.push(...wins.splice(wins.indexOf(w), 1)); draw();
        bar.onpointermove = (m) => { place(w, from[2] + (m.clientX - from[0]) * k, from[3] + (m.clientY - from[1]) * k); };
        bar.onpointerup = bar.onpointercancel = () => { bar.onpointermove = null; };
      };
      bar.onkeydown = (ev) => {
        const d = { ArrowLeft: [-60, 0], ArrowRight: [60, 0], ArrowUp: [0, -40], ArrowDown: [0, 40] }[ev.key];
        if (d) { ev.preventDefault(); place(w, w.x + d[0], w.y + d[1]); }
      };
      s.el.append(e);
      return e;
    });
  }
  function place(w, x, y) {
    w.x = Math.max(0, Math.min(on ? W + TW - WW : W - WW, x));
    const low = w.x + WW > W ? TH : H; // the tablet's screen is less high
    w.y = Math.max(0, Math.min(low - Math.min(w.h, low), y));
    draw();
    if (!moved && w.x > W - 60) { moved = true; say.textContent = "That is the idea: one desktop, two screens. Now draw on the tablet with your finger, pen or mouse."; }
  }
  function draw() {
    wins.forEach((w, z) => w.els.forEach((e, i) => {
      const s = screens[i], k = s.el.clientWidth / s.w;
      e.style.transform = `translate(${(w.x - s.x0) * k}px,${w.y * k}px) scale(${k})`;
      e.style.zIndex = z + 1;
    }));
  }

  // drawing: line width follows a pen's pressure, or the speed of a finger or mouse
  const strokes = [[]];
  const start = [[.1, .62], [.17, .4], [.24, .66], [.31, .38], [.38, .6], [.46, .42], [.55, .55]];
  start.forEach(([x, y], i) => strokes[0].push([x, y + .15, 3 + 9 * Math.abs(Math.sin(i * 1.1))]));
  function paint() {
    const r = ink.getBoundingClientRect(), d = devicePixelRatio || 1, cw = ink.clientWidth, ch = ink.clientHeight;
    if (!cw || !r.width) return;
    ink.width = cw * d; ink.height = ch * d;
    ctx.scale(d, d); ctx.lineCap = "round"; ctx.strokeStyle = "#7df0ad";
    const u = cw / 400;
    for (const s of strokes) {
      let px, py;
      s.forEach(([x, y, w], i) => {
        const X = x * cw, Y = y * ch;
        if (i) {
          const p = s[i - 1], mx = (p[0] * cw + X) / 2, my = (p[1] * ch + Y) / 2;
          ctx.beginPath(); ctx.moveTo(px ?? p[0] * cw, py ?? p[1] * ch);
          ctx.quadraticCurveTo(p[0] * cw, p[1] * ch, mx, my);
          ctx.lineWidth = Math.max(1, w * u); ctx.stroke();
          px = mx; py = my;
        }
      });
    }
  }
  const at = (e) => { const r = ink.getBoundingClientRect(); return [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height]; };
  let cur = null, drawn = false;
  ink.onpointerdown = (e) => {
    if (!on) return;
    if (!drawn) { drawn = true; strokes.length = 0; }
    ink.setPointerCapture(e.pointerId);
    cur = [[...at(e), 5]]; strokes.push(cur);
  };
  ink.onpointermove = (e) => {
    if (!cur) return;
    const [x, y] = at(e), p = cur[cur.length - 1], far = Math.hypot(x - p[0], y - p[1]);
    if (far < .004) return;
    const goal = e.pointerType === "pen" ? 1 + 13 * e.pressure : Math.max(2, 10 - far * 160);
    cur.push([x, y, p[2] * .7 + goal * .3]); paint();
  };
  ink.onpointerup = ink.onpointercancel = () => { cur = null; };

  plug.onclick = () => {
    on = !on;
    desk.classList.toggle("off", !on);
    plug.textContent = on ? "Unplug the tablet" : "Plug it back in";
    say.textContent = on ? "Connected again. Drag a window over to the tablet." : "The extra screen is gone and its windows are back on the monitor.";
    if (!on) wins.forEach((w) => { if (w.x + WW > W) [w.x, w.y] = w.home; });
    draw();
  };
  const ro = new ResizeObserver(() => { draw(); paint(); });
  ro.observe(desk);

  // pairing demo: the same rules as the real program
  const code = $("code"), guess = $("guess"), res = $("res");
  let secret, bad = 0, lock = 0;
  const fresh = () => { secret = String(crypto.getRandomValues(new Uint32Array(1))[0] % 1e6).padStart(6, "0"); code.textContent = secret; };
  fresh();
  guess.oninput = () => {
    guess.value = guess.value.replace(/\D/g, "");
    if (guess.value.length < 6) return;
    const v = guess.value, left = Math.ceil((lock - Date.now()) / 1000);
    guess.value = "";
    if (left > 0) res.textContent = `Locked. Even the right code is refused for ${left} more seconds.`;
    else if (v === secret) { bad = 0; fresh(); res.textContent = "Paired. The code has already changed, so nobody can use it again."; }
    else if (++bad >= 5) { bad = 0; lock = Date.now() + 60000; fresh(); res.textContent = "Five wrong tries: pairing is locked for 60 seconds, with a new code."; }
    else res.textContent = `Wrong code. ${5 - bad} ${bad === 4 ? "try" : "tries"} left before pairing locks.`;
  };
}
