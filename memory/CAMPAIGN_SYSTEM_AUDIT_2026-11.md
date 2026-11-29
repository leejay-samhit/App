# Campaign & Theme System — Phase 1 audit (read-only, Nov 2026)

## What exists today (reuse, don't replace)
| Module | Files | What it does | Gaps vs the brief |
|---|---|---|---|
| Branding | `routes/branding.py`, `core/branding.py`, `frontend/src/branding.tsx`, `src/theme.ts` | One global palette (`colors`) + gradient + app name/logo stored in `settings{id:"branding"}`; `theme_version` bump → clients refresh; theme applied at first frame from cache | No design-token versions/rollback history, no per-screen backgrounds (0 `ImageBackground` uses in the app), no intensity levels |
| Festival themes | `core/festival_themes.py`, `routes/festival_themes.py` | **Hard-coded** festival list (only **Deepavali** today) with colours, gradient, decor; apply/clear saves `pre_festival_*` so Clear restores the brand; editable banner text; AI artwork per slot (Gemini via Emergent key, needs balance) | Festivals live in code (adding one needs an app release), no calendar/dates, no schedule/expiry, no region, no review statuses for artwork |
| Shop layout | `routes/shop_layout.py`, `app/admin/shop-layout.tsx` | Block engine: background, section_header, text, content_box, banner_slider, product_grid, horizontal_slider, category_circles, flash_sale, offer_cards, brand_slider, announcement_strip, spotlight; scopes home/category; data sources manual/trending/…; curated product ids | Not linked to campaigns (no "campaign layout" versions to swap in/out) |
| Promo banners | `routes/promo_banners.py`, `app/admin/promo-banners.tsx` | Simple banner list | Superseded by shop-layout banner_slider (migrate endpoint exists) |
| Images | `core/image_store.py`, image library | Deduplicated storage, compression, review | Fine to reuse for campaign assets |
| Analytics | `routes/shop_layout_analytics.py` | Block impressions/clicks | Can be extended with campaign id |

## Proposed build order (one engine, extends the above)
1. **Campaign model in MongoDB** (`campaigns` + `campaign_versions`): move festivals from code into data (Deepavali migrated, kept identical), calendar dates per year, regions (state / pincode), intensity, tokens, per-screen backgrounds, banner, a linked shop-layout snapshot, product rules (manual / category auto with eligibility checks), status (draft/scheduled/active/paused/ended), priority.
2. **Resolver** `GET /theme/active?pincode=` — picks primary campaign by schedule + region + priority, falls back to brand; versioned asset URLs; same response for Android and Web.
3. **Client renderer** — `ScreenBackground` wrapper used by Shop, Services, Dashboard, Friends, Profile, etc.; checkout/wallet/security screens stay plain; cached last-good theme + instant default.
4. **Admin studio** — calendar (seeded with the full Indian festival + important-days list; movable dates entered per year and marked *verified* before publish), campaign editor, asset library (upload / ZIP / AI with review statuses), live preview using the same renderer, PREVIEW & ACTIVATE, schedule, pause, rollback.
5. **Scheduler** — backend job (same lease pattern as photo health) for activation, expiry and restore.
6. **Analytics + tests** — campaign-tagged impressions/clicks/orders; acceptance scenarios 1–10.

Prices, wallet, cashback and payments are never touched by any campaign step.
