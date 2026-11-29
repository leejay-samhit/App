# iter136 — Shop image restore-on-Back measurement helpers (pasted into browser_automation scripts)
CARD_STATE_JS = """() => {
  const vh = window.innerHeight; const out = [];
  document.querySelectorAll('[data-testid^="product-open-"]').forEach(el => {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.bottom < 130 || r.top > vh - 90) return;
    const id = el.getAttribute('data-testid').slice(13);
    const img = el.querySelector('[data-testid="product-img-' + id + '"]');
    const ph = !!el.querySelector('[data-testid="product-img-' + id + '-placeholder"]');
    const spinner = img ? !!img.parentElement.querySelector('[role="progressbar"]') : false;
    const d = img ? img.querySelector('div') : null;
    const bg = d && d.style.backgroundImage && d.style.backgroundImage !== 'none';
    const h = img ? img.querySelector('img') : null;
    const cx = r.left + r.width / 2, cy = Math.max(r.top + 20, 135);
    const top = document.elementFromPoint(cx, cy);
    out.push({id, ph, spinner, bg: !!bg, nat: h ? h.naturalWidth : 0, onTop: !!top && el.contains(top)});
  });
  return out;
}"""
SCROLL_JS = """() => { const a = document.querySelector('[data-testid^="product-open-"]'); let n = a;
  while (n && n !== document.body) { const s = getComputedStyle(n); if ((s.overflowY === 'auto' || s.overflowY === 'scroll') && n.scrollHeight > n.clientHeight) return n.scrollTop; n = n.parentElement; }
  return -1; }"""
# Preview DB has no photos on the PERFTEST catalogue at the test location, so the
# browser test injects a distinct real /api/img URL per product into the
# /api/products XHR response (client-side only; no data is modified).
INJECT_JS = r"""(() => {
  const KEYS = ['/api/img/0676a150ec4b113d67747763b8904f883f44ebc4.jpg','/api/img/91bd1bcad5ac797bdaaea078470a436e35d7b160.jpg','/api/img/a4bf3a9e6645bab8d6471750c9f5d358e91e4998.jpg'];
  const P = XMLHttpRequest.prototype, open = P.open;
  P.open = function(m, u) { this.__u = String(u || ''); return open.apply(this, arguments); };
  const fix = (x, raw) => {
    if (!/\/api\/products(\?|$)/.test(x.__u) || typeof raw !== 'string' || x.readyState !== 4) return raw;
    if (x.__fixed !== undefined) return x.__fixed;
    try { const d = JSON.parse(raw); const list = Array.isArray(d) ? d : (d.items || d.products || []);
      list.forEach((p, i) => { if (p && p.id && !p.image_url) { let h = 0; for (const c of p.id) h = (h * 31 + c.charCodeAt(0)) >>> 0; p.image_url = KEYS[h % 3] + '?pv=' + p.id; } });
      x.__fixed = JSON.stringify(d); } catch (e) { x.__fixed = raw; }
    return x.__fixed; };
  for (const k of ['responseText', 'response']) { const d = Object.getOwnPropertyDescriptor(P, k);
    Object.defineProperty(P, k, { configurable: true, get() { return fix(this, d.get.call(this)); } }); }
})();"""
