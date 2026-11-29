# iter139 — helpers (paste into browser_automation after exec of iter138_midscroll_retest.py)
# Shop home scroll node probe: stores the node on window.__shopNode so a later check can see if it was unmounted.
SHOP_NODE_JS = """() => { const a = document.querySelector('[data-testid^="home-cat-"]'); let n = a;
  while (n && n !== document.body) { const s = getComputedStyle(n); if ((s.overflowY === 'auto' || s.overflowY === 'scroll') && n.scrollHeight > n.clientHeight) { window.__shopNode = n; return {st: n.scrollTop, sh: n.scrollHeight}; } n = n.parentElement; }
  return null; }"""
OLD_NODE_JS = "() => window.__shopNode ? {connected: window.__shopNode.isConnected, st: window.__shopNode.scrollTop} : null"
# Hit-test at the mid-scroll tap point (100,450): shows whether the tap lands on a rendered card.
HIT_JS = """() => { const e = document.elementFromPoint(100, 450); let n = e; const chain = [];
  while (n && n !== document.body) { const t = n.getAttribute && n.getAttribute('data-testid'); if (t) chain.push(t); n = n.parentElement; }
  return {tag: e && e.tagName, chain: chain.slice(0, 2)}; }"""

# Flow used in iter139:
# 1. /shop: wheel 3x400 -> scrollTop 958, run SHOP_NODE_JS
# 2. click role=tab "Services" -> /services, check 'services-use-location', inputs 'Service or name'/'Pincode'
# 3. click role=tab "Shop" -> OLD_NODE_JS must be {connected: True, st: 958}; count /api/img requests in 3 s (expect 0)
