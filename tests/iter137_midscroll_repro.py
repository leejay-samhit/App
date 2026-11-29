# iter137 — mid-scroll tap → Back blank-grid repro (body pasted into browser_automation)
# Requires: g = {}; exec(open('/app/tests/iter136_shop_back_helpers.py').read(), g)
VIEW_JS = """() => { const vh = window.innerHeight; let n = 0, painted = 0;
  document.querySelectorAll('[data-testid^="product-open-"]').forEach(el => { const r = el.getBoundingClientRect();
    if (r.width === 0 || r.bottom < 130 || r.top > vh - 90) return; n++;
    const im = el.querySelector('img'); if (im && im.complete && im.naturalWidth > 0) painted++; });
  return {inView: n, painted, inDom: document.querySelectorAll('[data-testid^="product-open-"]').length}; }"""
