# iter138 — time-course probe after Back: logs scroll events (trusted/synthetic) + card window every 50 ms
PROBE_INSTALL_JS = """() => { window.__ev = []; const t0 = performance.now(); window.__t0 = t0;
  if (!window.__probeOn) { window.__probeOn = true;
    document.addEventListener('scroll', e => { const t = e.target; window.__ev.push({t: Math.round(performance.now() - window.__t0), st: t.scrollTop, h: t.clientHeight, trusted: e.isTrusted}); }, true); }
  return true; }"""
PROBE_RESET_JS = """() => { window.__ev = []; window.__t0 = performance.now(); return true; }"""
PROBE_SNAPSHOT_JS = """() => { const vh = window.innerHeight; const cards = [...document.querySelectorAll('[data-testid^="product-open-"]')];
  let vis = 0, painted = 0; cards.forEach(el => { const r = el.getBoundingClientRect(); if (r.width === 0 || r.bottom < 130 || r.top > vh - 90) return; vis++;
    const im = el.querySelector('img'); if (im && im.complete && im.naturalWidth > 0) painted++; });
  return {t: Math.round(performance.now() - window.__t0), n: cards.length, vis, painted}; }"""
