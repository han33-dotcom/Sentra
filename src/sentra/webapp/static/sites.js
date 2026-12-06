// Sites overview (#264): draws the navy city map and the site zones from #st-data, then opens a site's
// dashboard after a short zoom. Without script the site cards under the map are plain links.
(function () {
  var source = document.getElementById('st-data');
  var wrap = document.getElementById('st-map');
  if (!source || !wrap) { return; }
  var SITES = JSON.parse(source.textContent || '[]');
  var svg = wrap.querySelector('svg');
  var NS = 'http://www.w3.org/2000/svg';
  var reduce = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
  function esc(t) {
    return String(t).replace(/[&<>"']/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
    });
  }

  // ---------- city (deterministic, decorative) ----------
  var seed = 7;
  function rnd() { seed = (seed * 16807) % 2147483647; return seed / 2147483647; }
  function riverY(x) { return 400 + 0.08 * (x - 500) + 26 * Math.sin(x / 120); }
  function coastX(y) { return 900 + 18 * Math.sin(y / 70) + 8 * Math.cos(y / 31); }
  var parks = [[430, 40, 90, 70], [520, 300, 70, 60], [120, 450, 100, 80], [690, 470, 90, 60]];
  function inPark(x, y) {
    return parks.some(function (p) { return x > p[0] - 6 && x < p[0] + p[2] && y > p[1] - 6 && y < p[1] + p[3]; });
  }
  var blocks = '', bld = '', bld2 = '';
  var avX = [0, 4, 9, 13], avY = [0, 4, 8];
  for (var gy = 0, y = 6; y < 560; gy++) {
    var bh = 34 + Math.round(rnd() * 10);
    for (var gx = 0, x = 6; x < 1000; gx++) {
      var bw = 36 + Math.round(rnd() * 12), cx = x + bw / 2, cy = y + bh / 2;
      if (Math.abs(cy - riverY(cx)) > 30 && x + bw < coastX(cy) - 8 && !inPark(cx, cy)) {
        blocks += 'M' + x + ' ' + y + 'h' + bw + 'v' + bh + 'h' + (-bw) + 'z';
        var n = 1 + Math.floor(rnd() * 4);
        for (var k = 0; k < n; k++) {
          var w = 6 + rnd() * (bw / 2), h = 6 + rnd() * (bh / 2);
          var px = x + 3 + rnd() * (bw - w - 6), py = y + 3 + rnd() * (bh - h - 6);
          var r = 'M' + px.toFixed(1) + ' ' + py.toFixed(1) + 'h' + w.toFixed(1) + 'v' + h.toFixed(1) + 'h' + (-w).toFixed(1) + 'z';
          if (rnd() > 0.5) { bld += r; } else { bld2 += r; }
        }
      }
      x += bw + (avX.indexOf(gx % 14) >= 0 ? 12 : 6);
    }
    y += bh + (avY.indexOf(gy % 10) >= 0 ? 12 : 6);
  }
  var river = 'M-20 ' + riverY(-20).toFixed(1);
  for (var rx = 0; rx <= 920; rx += 20) { river += ' L' + rx + ' ' + riverY(rx).toFixed(1); }
  var coast = 'M1000 0 L' + coastX(0).toFixed(1) + ' 0';
  for (var cyy = 0; cyy <= 560; cyy += 10) { coast += ' L' + coastX(cyy).toFixed(1) + ' ' + cyy; }
  coast += ' L1000 560Z';
  var piers = '';
  for (var py2 = 60; py2 < 540; py2 += 70) { piers += 'M' + coastX(py2).toFixed(1) + ' ' + py2 + 'h' + (18 + rnd() * 14); }
  svg.querySelector('.st-city').innerHTML =
    '<path d="' + coast + '" fill="#040817"/>' +
    '<path d="' + coast.replace(/Z$/, '') + '" fill="none" stroke="#22307a" stroke-width="1.2"/>' +
    '<path d="' + piers + '" stroke="#1d2964" stroke-width="5"/>' +
    parks.map(function (p) { return '<rect x="' + p[0] + '" y="' + p[1] + '" width="' + p[2] + '" height="' + p[3] + '" rx="8" fill="#0c1d3d" stroke="#16305c"/>'; }).join('') +
    '<path d="' + blocks + '" fill="#0c1438"/><path d="' + bld + '" fill="#142058"/><path d="' + bld2 + '" fill="#111a4a"/>' +
    '<path d="' + river + '" fill="none" stroke="#040817" stroke-width="34" stroke-linecap="round"/>' +
    '<path d="' + river + '" fill="none" stroke="#1c2870" stroke-width="1" transform="translate(0 -17)"/>' +
    '<path d="' + river + '" fill="none" stroke="#1c2870" stroke-width="1" transform="translate(0 17)"/>' +
    '<path d="M0 120 C250 110 480 130 860 100" fill="none" stroke="#1f2c6c" stroke-width="2.5"/>' +
    '<path d="M500 0 C515 160 480 300 530 560" fill="none" stroke="#1f2c6c" stroke-width="2.5"/>';

  // ---------- links between sites ----------
  var links = '';
  for (var i = 0; i + 1 < SITES.length; i++) {
    var a = SITES[i], b = SITES[i + 1];
    links += '<path d="M' + a.x + ' ' + a.y + ' Q' + ((a.x + b.x) / 2) + ' ' + ((a.y + b.y) / 2 - 60) + ' ' + b.x + ' ' + b.y + '"/>';
  }
  svg.querySelector('.st-links').innerHTML = links;

  // ---------- zones ----------
  svg.querySelector('.st-sites').innerHTML = SITES.map(function (s) {
    var L = s.x - s.w / 2, T = s.y - s.h / 2, cw = 210, ch = 58, cx = s.x - cw / 2, cy = T - ch - 16, k = 16;
    var sig = s.signals ? '<tspan fill="#f5a524">' + s.signals + ' recent signal' + (s.signals > 1 ? 's' : '') + '</tspan>'
                        : '<tspan fill="#34d399">No recent signals</tspan>';
    var corners = [[L, T, 1, 1], [L + s.w, T, -1, 1], [L, T + s.h, 1, -1], [L + s.w, T + s.h, -1, -1]].map(function (c) {
      return 'M' + (c[0] + c[2] * k) + ' ' + c[1] + 'H' + c[0] + 'V' + (c[1] + c[3] * k);
    }).join('');
    return '<g class="st-zone-g" data-site="' + esc(s.id) + '" tabindex="0" role="link" aria-label="' + esc(s.name) + ', ' +
      esc(s.people) + ' people, ' + s.signals + ' recent signals. Open its dashboard">' +
      '<rect x="' + (L - 14) + '" y="' + (T - 14) + '" width="' + (s.w + 28) + '" height="' + (s.h + 28) + '" rx="16" fill="#6274ff" fill-opacity=".06"/>' +
      '<rect class="st-zone" x="' + L + '" y="' + T + '" width="' + s.w + '" height="' + s.h + '" rx="6" fill="#4153d8" fill-opacity=".16" stroke="#6274ff" stroke-width="1.5" stroke-dasharray="7 4"/>' +
      '<path d="' + corners + '" fill="none" stroke="#c3ccff" stroke-width="2.5"/>' +
      '<g class="st-dots"></g>' +
      '<line x1="' + s.x + '" y1="' + (cy + ch) + '" x2="' + s.x + '" y2="' + T + '" stroke="#4a5ac8" stroke-width="1"/>' +
      '<g class="st-card">' +
      '<rect x="' + cx + '" y="' + cy + '" width="' + cw + '" height="' + ch + '" rx="11" fill="#0d1433" stroke="#2c3a8c"/>' +
      '<text x="' + (cx + 14) + '" y="' + (cy + 24) + '" fill="#eef1ff" font-size="15" font-weight="600">' + esc(s.name) + '</text>' +
      '<text x="' + (cx + 14) + '" y="' + (cy + 44) + '" fill="#8f9bc7" font-size="13">' + esc(s.people) + ' people · ' + sig + '</text>' +
      (s.signals ? '<circle cx="' + (cx + cw - 16) + '" cy="' + (cy + 16) + '" r="5" fill="#f5a524"/><circle class="st-ping" cx="' + (cx + cw - 16) + '" cy="' + (cy + 16) + '" r="5" fill="none" stroke="#f5a524" stroke-width="2"/>' : '') +
      '</g></g>';
  }).join('');

  // ---------- participant dots (only people this user may see individually) ----------
  var dots = [];
  SITES.forEach(function (s) {
    var g = svg.querySelector('[data-site="' + s.id + '"] .st-dots');
    s.dots.forEach(function (p) {
      var hot = p.signals > 0, el = document.createElementNS(NS, 'g');
      el.innerHTML = (hot ? '<circle r="6" fill="none" stroke="#f5a524" stroke-width="1.6" class="st-ping"/><circle r="9" fill="none" stroke="#f5a524" stroke-opacity=".45"/>' : '') +
        '<circle r="4.5" fill="' + (hot ? '#f5a524' : '#dfe5ff') + '"><title>' + esc(p.id) + '</title></circle>';
      g.appendChild(el);
      var d = {el: el, s: s, sp: 0.12 + Math.random() * 0.18};
      d.x = s.x + (Math.random() - 0.5) * s.w * 0.7; d.y = s.y + (Math.random() - 0.5) * s.h * 0.7;
      pick(d); dots.push(d);
    });
  });
  function pick(d) { d.tx = d.s.x + (Math.random() - 0.5) * (d.s.w - 30); d.ty = d.s.y + (Math.random() - 0.5) * (d.s.h - 30); }
  function tick() {
    dots.forEach(function (d) {
      var dx = d.tx - d.x, dy = d.ty - d.y, m = Math.hypot(dx, dy);
      if (m < 1) { pick(d); } else { d.x += dx / m * d.sp; d.y += dy / m * d.sp; }
      d.el.setAttribute('transform', 'translate(' + d.x.toFixed(1) + ' ' + d.y.toFixed(1) + ')');
    });
    if (!reduce) { requestAnimationFrame(tick); }
  }
  tick();

  // ---------- hover, keyboard, zoom then open ----------
  function hot(id, on) {
    document.querySelectorAll('[data-site="' + id + '"]').forEach(function (e) { e.classList.toggle('hot', on); });
  }
  var vb = [0, 0, 1000, 560], anim = null, leaving = false;
  function zoomTo(target, duration, done) {
    var from = vb.slice(), t0 = performance.now();
    duration = reduce ? 1 : duration;
    function step(now) {
      var k = Math.min(1, (now - t0) / duration), e = 1 - Math.pow(1 - k, 3);
      vb = from.map(function (v, i) { return v + (target[i] - v) * e; });
      svg.setAttribute('viewBox', vb.map(function (v) { return v.toFixed(2); }).join(' '));
      if (k < 1) { anim = requestAnimationFrame(step); } else if (done) { done(); }
    }
    anim = requestAnimationFrame(step);
  }
  function open(id) {
    var s = SITES.filter(function (x) { return x.id === id; })[0];
    if (!s || leaving) { return; }
    leaving = true;
    var w = Math.max(s.w, s.h * 1000 / 560) * 1.5, h = w * 560 / 1000;
    wrap.classList.add('zooming');
    svg.querySelectorAll('.st-zone-g').forEach(function (g) { g.style.opacity = g.dataset.site === id ? 1 : 0.15; });
    zoomTo([s.x - w / 2, s.y - h / 2, w, h], 650, function () { window.location.href = s.href; });
  }
  document.querySelectorAll('[data-site]').forEach(function (e) {
    e.addEventListener('mouseenter', function () { hot(e.dataset.site, true); });
    e.addEventListener('mouseleave', function () { hot(e.dataset.site, false); });
    e.addEventListener('click', function (ev) { ev.preventDefault(); open(e.dataset.site); });
    e.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); open(e.dataset.site); }
    });
  });
  // Coming back with the browser's back button shows the whole map again.
  window.addEventListener('pageshow', function () {
    leaving = false; vb = [0, 0, 1000, 560]; svg.setAttribute('viewBox', '0 0 1000 560');
    wrap.classList.remove('zooming');
    svg.querySelectorAll('.st-zone-g').forEach(function (g) { g.style.opacity = 1; });
  });
})();
