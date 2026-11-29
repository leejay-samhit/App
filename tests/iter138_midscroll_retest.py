# iter138 — retest of mid-scroll tap -> Back blank grid after useListWindowRestore fix
# Body pasted into browser_automation; requires iter136 helpers + iter137 VIEW_JS.
import time
g = {}
exec(open('/app/tests/iter136_shop_back_helpers.py').read(), g)
exec(open('/app/tests/iter137_midscroll_repro.py').read(), g)
INJECT_JS, VIEW_JS, SCROLL_JS = g['INJECT_JS'], g['VIEW_JS'], g['SCROLL_JS']
BASE = "https://slangcart-tracking.preview.emergentagent.com"


async def login_and_open_women(page):
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.context.grant_permissions(["geolocation"])
    await page.context.set_geolocation({"latitude": 13.7484, "longitude": 79.7027})
    await page.add_init_script(INJECT_JS)
    await page.goto(BASE + "/", wait_until="domcontentloaded")
    await page.wait_for_selector('[data-testid="login-email-open"]', timeout=30000)
    await page.click('[data-testid="login-email-open"]', force=True)
    await page.fill('[data-testid="login-email-input"]', "testbuyer@test.com")
    await page.fill('[data-testid="login-password-input"]', "Test@1234")
    await page.click('[data-testid="login-submit-button"]', force=True)
    await page.wait_for_timeout(4000)
    await page.goto(BASE + "/shop", wait_until="domcontentloaded")
    await page.wait_for_selector('[data-testid^="home-cat-"]', timeout=30000)
    await page.locator('[data-testid^="home-cat-"]', has_text="Women").first.click(force=True)
    await page.wait_for_url("**/shop-category/**", timeout=15000)
    await page.wait_for_selector('[data-testid^="product-open-"]', timeout=20000)
    await page.wait_for_timeout(2000)


async def time_to_painted(page, limit_ms=4000):
    t0 = time.time()
    first = None
    while (time.time() - t0) * 1000 < limit_ms:
        v = await page.evaluate(VIEW_JS)
        if first is None:
            first = v
        if v["inView"] > 0 and v["painted"] == v["inView"]:
            return int((time.time() - t0) * 1000), v, first
        await page.wait_for_timeout(100)
    return None, await page.evaluate(VIEW_JS), first


async def midscroll_try(page, n, settle_after_back=0):
    await page.mouse.move(195, 450)
    for _ in range(3):
        await page.mouse.wheel(0, 900)
        await page.wait_for_timeout(60)
    await page.mouse.wheel(0, 300)
    await page.mouse.click(100, 450)
    try:
        await page.wait_for_url("**/product/**", timeout=8000)
    except Exception:
        print(f"try {n}: tap did not open a product; view={await page.evaluate(VIEW_JS)}")
        await page.mouse.wheel(0, -30)
        await page.wait_for_timeout(1000)
        return None
    st_fwd = None
    await page.wait_for_timeout(1500)
    await page.go_back()
    await page.wait_for_url("**/shop-category/**", timeout=8000)
    # iter138: poll 2.5 s — the first poll can show the stale (pre-hide) window that is
    # replaced ~110 ms later, so time-to-painted = start of the final stable painted run.
    t0 = time.time(); snaps = []
    while (time.time() - t0) < 2.5:
        v = await page.evaluate(VIEW_JS); v["t"] = int((time.time() - t0) * 1000); snaps.append(v)
        await page.wait_for_timeout(80)
    ms = None
    for s in reversed(snaps):
        if s["inView"] > 0 and s["painted"] == s["inView"]: ms = s["t"]
        else: break
    v = snaps[-1]
    st = await page.evaluate(SCROLL_JS)
    blank = v["inView"] == 0
    print(f"try {n}: scrollTop={st} first={snaps[0]} final={v} stable_painted_from_ms={ms} BLANK={blank} PARTIAL={not blank and v['inView'] < 4}")
    if blank:
        await page.screenshot(path=f".screenshots/i138_blank_{n}.jpeg", quality=40, full_page=False)
        await page.mouse.move(195, 450)
        await page.mouse.wheel(0, -30)
        await page.wait_for_timeout(800)
    return {"ms": ms, "blank": blank, "st": st, "partial": (not blank and v['inView'] < 4)}
