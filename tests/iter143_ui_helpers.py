# Iter143 UI helpers: login as admin/buyer on Expo web preview
import os
BASE = "https://slangcart-tracking.preview.emergentagent.com"

async def login(page, email, password):
    await page.goto(BASE + "/login", wait_until="domcontentloaded")
    await page.wait_for_timeout(3000)
    if await page.locator('[data-testid="login-email-open"]').count():
        await page.click('[data-testid="login-email-open"]', force=True)
        await page.wait_for_timeout(500)
    await page.fill('[data-testid="login-email-input"]', email)
    await page.fill('[data-testid="login-password-input"]', password)
    await page.click('[data-testid="login-submit-button"]', force=True)
    await page.wait_for_timeout(4000)
    print("after login url:", page.url)

async def login_admin(page):
    await login(page, os.environ["ADMIN_EMAIL"] if os.environ.get("ADMIN_EMAIL") else "support@slangcart.com", os.environ["ADMIN_PASSWORD"])
