# HUSEHOLD - Household Management App

A lightweight web application for managing household tasks, shopping lists, cooking plans, and recipes. Designed to run on a Raspberry Pi with 2 household members.

## 🏗️ Architecture

- **Backend**: Django 5.2 + Django REST Framework + SimpleJWT
- **Frontend**: React 18 + Vite + Tailwind CSS (default spacing/type scale, Eukalyptus palette, class-based dark mode), [Phosphor](https://phosphoricons.com) icons (MIT; "fill" for content, outline/filled for inactive/active nav tabs)
- **Database**: SQLite3
- **Server**: Nginx + Gunicorn
- **Deployment**: Raspberry Pi 3 (1GB RAM) — see [PLANNING.md](PLANNING.md) for the full domain model and phased build plan

## 📁 Project Structure

```
husehold/
├── backend/                 # Django REST API
│   ├── config/             # Django settings
│   ├── household/          # Main app
│   │   ├── models.py       # Database models
│   │   ├── views.py        # API views
│   │   ├── serializers.py  # REST serializers
│   │   └── urls.py         # API routes
│   ├── manage.py
│   ├── requirements.txt
│   ├── .env.example
│   └── README.md
├── frontend/               # React application
│   ├── src/
│   │   ├── pages/         # Page components
│   │   ├── components/    # Reusable components
│   │   ├── services/      # API client
│   │   ├── App.jsx
│   │   └── main.jsx
│   ├── index.html
│   ├── package.json
│   ├── vite.config.js
│   ├── tailwind.config.js
│   └── README.md
├── PLANNING.md            # Domain model, class diagrams, phased build plan
├── PHASE1_PLAN.md         # Phase 1 (task engine) implementation plan
├── DEPLOYMENT.md          # Raspberry Pi setup guide
├── deploy.ps1             # Run this from the laptop to deploy
└── deploy.sh              # Runs on the Pi (invoked by deploy.ps1, not directly)
```

## 📲 Stay logged in / installing on a phone

- **Refresh tokens last 180 days and rotate on every use** (`SIMPLE_JWT` in `backend/config/settings.py`) — the frontend's axios interceptor (`frontend/src/services/api.js`) swaps an expired access token for a new one automatically, so a session survives as long as the app is opened at least once every 180 days. No separate "stay logged in" checkbox is needed.
- **Push notifications** are delivered by the browser's push service, not by the open tab — they arrive even when the app is closed or the JWT session has logged out, as long as the subscription (registered once via the Settings page) is still valid.
- **Home Screen on iPhone**: Safari → Share → "Add to Home Screen" (`frontend/public/manifest.webmanifest` + `apple-mobile-web-app-capable` make it open full-screen, no browser chrome). iOS only allows Web Push for a page added to the Home Screen — open the app from the Home Screen icon at least once, log in, then enable push in Settings from there.

## 🚀 Quick Start (Local Development)

### Backend Setup

```bash
cd backend
python3 -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Backend runs at: `http://localhost:8000/api`
Admin panel: `http://localhost:8000/admin`

### Frontend Setup

```bash
cd frontend
npm install
cp .env.example .env
npm run dev
```

Frontend runs at: `http://localhost:3000`

## 📱 Features

- **Household Plan**: recurring tasks (RFC 5545 recurrence via a friendly picker, no raw RRULE editing), a color-coded weekly calendar (tasks are moved by tapping a day chip on the card -- the main way on phones -- or by drag and drop on laptop; every move shows a toast with Undo), a backlog for tasks with no fixed day, one-off tasks, and three distinct modes on one page — calendar (browse/act on any week), config (manage recurring tasks, member colors), and weekly planning (assign/organize next week's tasks, with carried-over-from-last-week items called out)
- **Task actions**: complete, skip (this occurrence only), snooze (defers to next week's backlog while leaving a greyed-out marker behind), reassign, delete, and undo for any resolved state
- **Assignment modes**: fixed member, alternating (rotates between household members; skipping doesn't advance the rotation), or decided during weekly planning
- **Weekly planning reminder**: a configurable recurring system task (day/time, same assignment modes) that shows the target week's date range in its own name and can jump you straight into planning mode
- **Shopping Lists**: multiple lists, each with a favorite flag (the Cooking Plan will write into it) and optional per-member visibility; items carry a quantity and unit, autocomplete from the ingredient catalogue, are editable in place (title/quantity/unit) after creation, and completed items can be cleared in one click. **Works offline** (no reception in the shop): the service worker (`public/sw.js`) keeps the app shell, the last lists/items/units/categories are stored per user on the device (`services/apiCache.js`), and ticking off / adding items while offline goes into an outbox (`services/shoppingOutbox.js`) that is sent automatically once back online -- ticks as an explicit state (never a toggle, so a late sync can't undo the other person's tick), new items with a `client_uuid` (no duplicates on replay), and the purchase history dated to the actual tick. A banner shows offline state and pending changes; editing, deleting and clearing completed items stay online-only
- **Shopping history**: ticking an item off logs a purchase (a snapshot, so it survives deleting the item or clearing completed ones; un-ticking undoes it). The Shopping page's "History" tab shows the selected list's most-bought items (with "add again", which adds to that same list) and recent purchases by day, searchable and filterable by period. "Recent purchases" are grouped like the cooking history (last month / older than a month / older than a year, each foldable, newest open, all open while searching) and always load every page of the history
- **Recipes**: structured ingredients (free-text entry, auto-created case-insensitively) with quantity/unit/note, servings scaling with kitchen-fraction rounding, meal types, labels, 1-5 star ratings per member (both scores + average shown), prep/cook time, source link, notes. Import recipes from: (1) **pasted text** (e.g. recipe from website caption), (2) **up to 3 photos** of cookbook pages (via Claude vision), (3) **URL** (tries JSON-LD first, falls back to Claude), (4) **social media video** (Instagram, TikTok, YouTube Shorts, etc. — downloads audio via `yt-dlp`, transcribes via Whisper, extracts recipe via Claude). All imports produce a reviewable draft before saving; photo limit, transcription quality, and extracting invalid URLs are all handled gracefully. The list is sorted A-Z by default, with a sort menu next to the filters (name Z-A, best/worst rated -- unrated last --, recently/not recently cooked -- never cooked counts as longest ago); the choice is remembered per device. `/recipes?open=<id>` opens a recipe directly (used by the ingredient config)
- **Cooking log**: "I cooked this" on a recipe records the date and servings (last-cooked / times-cooked are derived from the log), followed by a rate-after-cooking prompt; queryable by day or range for the upcoming Cooking Plan. The recipe view shows the full history in three foldable periods (last month / older than a month / older than a year) with a count each
- **Bilingual config**: labels, meal types and units have a German name (required) and an English name (optional, falls back to German); ingredients are single-language free text. All editable under Settings. In the ingredient list, "in N recipes" unfolds the recipes that use the ingredient, each linking to it. Catalogue entries are either an *ingredient* or a *shopping article* (`Ingredient.kind`: household goods/errands that only appear on shopping lists); the config list shows ingredients by default with a filter for articles, and recipe suggestions use ingredients only -- an article used in a recipe becomes an ingredient. New entries get category, preferred unit and (for shopping list entries) kind from at most one Claude Haiku call (`services/ingredient_enrichment.py`; the free dictionary still decides the category first; never overwriting a choice). Backfills: `manage.py predict_ingredient_units [--dry-run]` (units), `manage.py classify_ingredients [--dry-run]` (kind of entries used in no recipe). Ingredient names in a recipe (view) and a link icon per line (edit form, new tab) open the ingredient in the catalogue (`/recipe-shopping-config?ingredient=<id>&name=...`, section opened, row marked); Back returns to the recipe. Renaming an ingredient changes it in every recipe (lines reference the catalogue entry) and keeps the old name as an alias -- like a merge -- so step text mentioning it stays highlighted and typing it again links to the renamed entry instead of creating a duplicate (shopping items and purchase history keep their own title snapshot)
- **Cooking Plan**: a weekly meal plan (lunch/dinner by default, configurable) -- edited on its own page, `/cooking-plan`, laid out like the household plan (one column per day from laptop width, stacked on phones, the day's Google Calendar events on top); its config autosaves. Dishes are picked from five suggestion buckets per meal type — *craving* (rating and "not cooked lately" combined), *best rated*, *not cooked in a while* (capped at a configurable count, default 10), *random picks*, *rest* — or by search/label; a **free dish** (no recipe -- ready meal, takeaway...) needs just a name; a dish can be re-planned as "leftovers of ..." (no task, no extra shopping) but only into a slot *after* the source dish (a later day, or a later meal the same day) -- enforced on create/edit and when dragging the cook task, and a snoozed dish carries its leftovers along by the same number of days. Cooking plan config's `default_excluded_from_shopping_list` per ingredient controls which staples start unticked in the shopping step. Planning is **step 1 of the weekly household planning** (a modal offers it first, with a status line and a skip) and is also driven by its own recurring **weekly meal planning** task ("Plan now" opens the plan for next week). "Finish plan" creates **one cook task per dish/free dish** in the household plan, where it is assigned and dragged like any task (moving/skipping/snoozing/deleting the task moves/removes the dish), then previews every remaining dish's shopping lines (untick dishes/ingredients, merges equal ingredient+unit) before returning to household planning. Ticking a cook task off logs the cooking (`MealEvent`, skipped for free dishes) and asks for a rating if the user has none yet and the dish has a recipe. *Best rated* is the top percentile of the rated recipes *craving* left over (craving weighs ratings heavily, so taking it of all recipes left the bucket empty); the collapsible *rest* section has its own search (title or ingredient)
- **Packing Lists**: organize items for trips (luggage, what to bring). A list has a start/end date and a set of trip participants; items are organized under optional reusable buckets ("Summer Kit", "Toiletries", ...). Each item optionally carries a quantity and is assignable to one household member (creating one row per person, e.g. "Schlafanzug - Tim" and "Schlafanzug - Eva" are separate items). A copy action lets you clone a previous trip's list into a new one with items unpacked. Integration with notifications: a "trip starting tomorrow" alert goes to that trip's own participants. Buckets are templates that can be added to any list (items are copied, so editing a bucket afterward doesn't change lists it was already added to)
- **Analytics**: read-only overview of household activity — most-cooked dishes, most-bought ingredients, task completion rates, shopping frequency, and more. Powered by the existing audit fields on config changes (who changed what, when) without needing a separate audit table. Task completion is credited to the assignee; a completed task assigned to nobody (unclaimed cook task, "anyone" chore) counts for whoever ticked it off (latest `completed` event). The completion bar has an "open" segment, so it always adds up to 100%
- **Dashboard**: welcome message, a KPI overview (shopping/recipes/meals/overdue tasks/vouchers/trips, whole tile clickable) with shortcuts, "my open household tasks" grouped by overdue/today/this-week followed by the rest of the household's overdue tasks in the same card, this week's completion progress (overall plus per member, "Bravo, alles geschafft!" once everything is done), today's planned meals with the cook's avatar (leftovers: whoever cooks the original dish) and a one-click "mark cooked", and a weekly preview that can page through weeks (back-to-this-week button). On phones the panels reorder: open tasks, today's meals, progress, week, KPIs
- **Avatars & member colors**: task icons take the assignee's color (gray when unassigned) and task cards/rows show a small avatar (photo, else initial on the member color, gray placeholder when unassigned). The dashboard greeting shows your own avatar; a photo that fails to load falls back to the initial
- **Icons**: tasks (recurring and one-off) and shopping categories offer a curated quick-pick plus "Weitere…" — a searchable picker over all ~1500 Phosphor icons (English names). Every picked icon is loaded on its own (a few KB), never the whole library; the picker loads only the icons scrolled into view
- **Calendar overlay**: Google Calendar events show on every day they touch (all-day and multi-day timed events) in the dashboard week, the household plan and the cooking plan. Sync failures are recorded (`failing_since`, `last_error`): Settings then shows a warning (with "Reconnect" when Google revoked the token, `invalid_grant`), and a `calendar_sync_failed` notification goes out once per outage -- immediately for a revoked token, otherwise after 2 failed runs in a row
- **Dark mode**: Light/Dark/System in Settings; light-only markup is remapped centrally in `index.css`
- **Navigation**: laptop -- dark eucalyptus top bar (logo, main pages, "Weitere", account menu); phones -- no top bar, a dark bottom tab bar instead: logo (Start) · Einkauf · Haushalt · Kochplan · Rezepte · Mehr, where "Mehr" opens a sheet with your profile (change picture, log out), the remaining pages and settings
- **Account**: profile avatar (upload/preview/remove; center-cropped and downscaled to 400px JPEG in the browser before upload; replacing it deletes the previous file on the server) via the laptop account menu or the phone's "Mehr" sheet, alongside Settings and Logout
- **App feel**: pages you visited open instantly (GETs are served from an in-memory cache and refreshed in the background, `services/apiCache.js`), grey placeholders on first load, deleting tasks/shopping items/dishes/vouchers/recipes shows an undo snackbar instead of a confirm dialog, swipe gestures on phones (shopping item: right = tick, left = delete; task: right = done, left = snooze), dialogs slide up as bottom sheets on phones, empty states suggest the next step; on phones, a dialog/bottom sheet (and the "Mehr" sheet) closes by pulling it down when its content is scrolled to the top (`hooks/useSheetDismiss.js`)
- **Settings**: household name and timezone (used for "today"/"overdue" comparisons, not the server's own timezone; both autosave), language (German/English), light/dark/system theme, notification preferences; a "Connected Services" section shows which optional services are configured and the health of the cron jobs (notifications, calendar sync, nightly backup: last success, or failing / not running since when)
- **Popups for create/edit**: new vouchers, new/edit packing lists and editing a shopping list (name, favorite, delete) open as dialogs; the packing lists page opens the next/current trip automatically (else the latest past one, else the latest archived)
- **Notifications**: email (SMTP) and Web Push, per-type/per-channel toggles, for tasks due today, weekly household planning due, weekly meal planning due and "Cooking today: <dish>" (goes to the assignee, or to the whole household while unassigned, from 08:00) — **each member picks their own notification language in Settings** (German by default, independent of the browser's app language), so a household can read email/push in two languages; delivered by a cron-driven management command, not a background daemon; test-email/test-push buttons in Settings for on-demand verification. Further types: task overdue, voucher expiring soon, trip starting tomorrow, shopping list activity (items ticked off / added), and Google Calendar sync failing (see Calendar overlay), and a background job (backup, notifications, calendar sync) failing repeatedly or no longer running
- **Vouchers**: track gift/store vouchers (monetary, redeemed down over time with a logged history) and non-monetary gifts (e.g. a dinner invitation, marked used in one go); soonest-expiring first, auto-archived once fully used or manually archived, with an "expiring soon" (next 6 months) indicator on each card and a household-overview count; inline editing (value/currency locked once a redemption has been logged)
- **Nightly backups**: a cron-driven `backup_db` command writes a consistent SQLite snapshot plus `media/` (avatars) as one `.tar.gz` to the FritzBox NAS every night at 03:00 and keeps the newest 7. Before writing it checks the snapshot (SQLite integrity check, users/members present, not under half the rows of the last backup) and that the NAS is really mounted; if anything fails it emails a warning and leaves the existing backups untouched. A "Backup OK" summary mail goes out every Sunday (a missing one means the Pi or cron is down), and a low-space warning when fewer than 3 more backups fit. Setup and restore steps: [DEPLOYMENT.md](DEPLOYMENT.md) section 13. Like the other cron jobs it records every run (`JobRun`, `services/jobs.py`); a failed or missed backup also triggers a one-time `job_failing` push/email to the household (see DEPLOYMENT.md section 13)
- **User Authentication**: JWT-based auth
- **Responsive Design**: Works on mobile and desktop

## 🔌 API Endpoints

- `POST /api/auth/token/` - Login
- `POST /api/auth/token/refresh/` - Refresh token
- `GET /api/users/me/` - Current user
- `GET/POST/PATCH/DELETE /api/shopping-lists/` - Shopping lists (empty `visible_to` = everyone); action `clear-completed/`
- `GET/POST/PATCH/DELETE /api/shopping/?list=<id>` - Shopping list items; `POST toggle_completed/` (ticking off / un-ticking also writes / removes the purchase record); `toggle_completed/` takes an optional `completed` (set explicitly instead of toggling) and `completed_at` (ISO time of an offline tick, dates the purchase record); a create with an already-known `client_uuid` returns the existing item (200)
- `GET /api/purchases/` (`?list=`, `?q=`, `?start=&end=`), `GET /api/purchases/summary/` (most-bought, same filters, `?limit=`) - Read-only purchase history
- `GET/POST/PATCH/DELETE /api/recipes/` - Recipes with nested ingredients (`?q=`, `?label=`, `?category=`); `POST/DELETE {id}/rate/` sets or clears the caller's 1-5 rating; `POST /api/recipes/import/` imports a recipe draft (mode: `text`, `photo`, `url`, `social`) and returns a reviewable draft without saving
- `GET /api/ingredient-categories/` - Shopping list category lookup (icon, color, sort order)
- `GET/POST/DELETE /api/meal-events/` - Cooking log (`?recipe=`, `?date=`, `?start=&end=`); create/delete only
- `GET/POST/PATCH/DELETE /api/units/`, `/api/ingredients/` (`?q=`, `?kind=ingredient|article`), `/api/labels/`, `/api/meal-categories/` - Config lookup tables (`GET /api/ingredients/{id}/recipes/` lists the recipes using an ingredient, id + title A-Z); deleting one still used by a recipe returns 409
- `GET/POST/PATCH/DELETE /api/cooking-plan-entries/` (`?start=&end=`) - Planned dishes (`kind` cook|leftovers); `POST finalize/` creates the missing cook tasks for a date range, `GET shopping-preview/?start=&end=` returns every open dish with scaled ingredient lines
- `GET /api/cooking-suggestions/?meal=<id>[&exclude=1,2][&seed=n]` - The five suggestion buckets for a meal type
- `GET/PATCH /api/cooking-plan-config/` - Suggestion tuning (percentile, thresholds, weights, counts) and the meals shown in the plan
- `POST /api/shopping-lists/{id}/add-ingredients/` - Add (merge) ticked ingredient lines; optional `entries: [id, ...]` stamps those cooking-plan dishes as `shopping_added_at` (so a later shopping-preview shows "already on the list" instead of offering to re-add automatically); `GET /api/recipes/{id}/shopping-lines/?servings=` - one recipe's scaled lines
- `GET/POST /api/task-definitions/` - Recurring task templates (DELETE requires `?confirm=true` if it has occurrences)
- `GET/POST /api/task-instances/` - Task occurrences (`?start=&end=` generates+lists a date range); actions: `reassign/`, `snooze/`, `skip/`, `reopen/`, `postpone/`, `complete/`
- `GET/PATCH /api/members/` - Household members (color, avatar); `GET /api/members/me/`; `DELETE /api/members/{id}/avatar/`
- `GET/PATCH /api/household-settings/` - Household name, timezone (singleton)
- `GET/PATCH /api/notification-preferences/` - Current user's per-type email/push toggles (rows auto-created on first access); notification language lives on `HouseholdMember.notification_language`, editable via `PATCH /api/members/{id}/`
- `GET/POST/DELETE /api/push-subscriptions/` - Current user's registered Web Push devices
- `GET /api/vapid-public-key/` - Public VAPID key for the frontend's `pushManager.subscribe()`
- `POST /api/notifications/test-email/`, `POST /api/notifications/test-push/` - Send a one-off test notification to the current user (used by the Settings page buttons)
- `GET/POST/PATCH/DELETE /api/vouchers/` - Vouchers; actions: `redeem/` (logs a `VoucherRedemption`, auto-archives once the balance hits 0 or for a non-monetary voucher), `toggle-archived/` (manual archive/unarchive)
- `GET/POST/PATCH/DELETE /api/packing-lists/` - Packing lists (start/end date, participants); actions: `copy/` (clone list with items unpacked), `add-bucket/` (merge a bucket's items)
- `GET/POST/PATCH/DELETE /api/packing-list-items/` - Items in a packing list (quantity, assigned person, packed status); each unique text+assignee pair per list, quantities merge when adding a bucket item that already exists
- `GET/POST/PATCH/DELETE /api/packing-buckets/` - Reusable bucket templates; actions: `add/` to a list
- `GET/POST/PATCH/DELETE /api/packing-bucket-items/` - Items in a bucket template
- `GET /api/analytics/` - Read-only activity insights (most-cooked, most-bought, completion rates, etc.)

## 🐧 Raspberry Pi Deployment

Complete setup guide: See [DEPLOYMENT.md](DEPLOYMENT.md)

Quick summary:
1. Install dependencies on Pi
2. Clone repository
3. Setup backend (virtualenv, migrations, superuser)
4. Build frontend
5. Configure Gunicorn + Nginx with HTTPS (self-signed cert — required for Web Push)
6. Schedule `send_notifications` (and `sync_google_calendar`) via cron
7. Mount the FritzBox NAS and schedule the nightly `backup_db` via cron (DEPLOYMENT.md section 13)

Access at: `https://<pi-ip>` (self-signed cert — browser warns once per device, accept permanently)

## 📝 Database Models

- **HouseholdMember**: role, color, avatar
- **HouseholdSettings**: singleton — household name, timezone
- **ShoppingList** / **ShoppingListItem**: named lists (favorite flag, optional member visibility) and their items (quantity, unit, optional ingredient link, source)
- **Recipe**: title, servings, times, source link, notes, meal-type and label M2Ms
- **RecipeIngredient** / **Ingredient** / **UnitOfMeasure**: structured ingredient lines against a shared, case-insensitively unique ingredient catalogue and plain (non-converting) unit labels; an ingredient's `preferred_unit` is pre-selected when it is added without a unit (auto-predicted for new ingredients, see `services/ingredient_units.py`); `kind` (ingredient / shopping article)
- **IngredientCategory**: shopping list category (e.g. "Produce", "Dairy", "Meat") — bilingual, icon (curated key like `produce` or any Phosphor icon name like `Carrot`), color, sort order; auto-categorized via a German dictionary (instant, free) or Claude Haiku fallback (optional API cost)
- **Label** / **MealTimeCategory**: bilingual (`name_de` required, `name_en` optional), seeded with editable starter sets
- **PurchaseRecord**: one logged purchase — title/quantity/unit/list name snapshot, date, who ticked it off (~200 bytes each, well under 1 MB/year for two people)
- **RecipeRating**: one 1-5 score per (recipe, member)
- **MealEvent**: one logged cooking of a recipe — date, servings made, who logged it
- **CookingPlanEntry**: one planned meal — date, meal type, kind (cook / leftovers / free), recipe (null for `free`, which has a plain `title` instead), servings; a cook/free entry owns one `HouseholdTaskInstance` (`system_action=cook_meal`) and, once cooked (recipe-backed only), a `MealEvent`
- **CookingPlanConfig**: singleton — suggestion tuning and which meal types the plan shows
- **HouseholdTaskDefinition**: recurring task template (RRULE recurrence, icon — curated key or Phosphor name, same for a one-off task's `standalone_icon` —, assignment mode, optional system_action like the weekly planning reminder)
- **HouseholdTaskInstance**: one occurrence — either generated from a definition, or standalone (one-off, `definition=None`); tracks `occurrence_date` (immutable, what generation keys on) separately from `scheduled_date` (mutable, what dragging/postponing changes) to avoid regenerating duplicates
- **HouseholdTaskEvent**: audit trail per instance (created/reassigned/snoozed/skipped/postponed/completed/reopened)
- **NotificationPreference**: per-user, per-type email/push toggles
- **PushSubscription**: one row per browser/device registered for Web Push
- **NotificationLog**: records a sent (task instance, user, type, channel) combination so the cron command never double-sends
- **Voucher**: gift/store voucher — title, from, location, optional currency/value, expiry, archived flag
- **VoucherRedemption**: one logged use of a voucher — amount used and remaining balance snapshot (both blank for a non-monetary voucher's single "mark used" entry), who logged it
- **PackingList**: trip packing list — start/end date, optional archived flag, participant M2M
- **PackingListParticipant**: one trip participant
- **PackingListItem**: one item — optional quantity, optional assigned member, packed status (checkbox), optional bucket source reference
- **PackingBucket**: reusable bucket template — free-text name, created/updated tracking via `AuditableMixin`
- **PackingBucketItem**: one item in a bucket — same text/quantity/assignee structure as `PackingListItem`

## 🔧 Development

### Add a new API endpoint

1. Create model in `backend/household/models.py`
2. Create serializer in `backend/household/serializers.py`
3. Create viewset in `backend/household/views.py`
4. Register in `backend/household/urls.py`
5. Add its client methods in `frontend/src/services/api.js` -- list reads via `getAllPages(path, params)`, never a bare `api.get`: list endpoints are paginated (`PAGE_SIZE` 100) and `getAllPages` fetches every page, returning page 1's response with all rows in `results`. Only an explicit `page` param returns a single page (used by `LookupEditor`'s "load more")

### Add a new page

1. Create component in `frontend/src/pages/`
2. Import in `frontend/src/App.jsx`
3. Add route

### UI conventions

- **Tailwind scale**: default spacing and font sizes — don't override them in `tailwind.config.js` (a doubled scale once broke every component). Buttons get their size/padding from their own classes; the global `button` rule only sets the focus ring.
- **Colors**: Eukalyptus for primary actions, links, selection and highlights (no blue/black selected states); `.btn-primary`/`.btn-secondary`/`.btn-danger`, `.icon-btn` (round 36px tap target for glyph-only actions).
- **Sizes and shapes**: buttons are `.btn .btn-sm` (~32px) or `.btn .btn-md` (~40px, page/dialog actions); no text below 12px; cards/panels `rounded-xl`, buttons/fields/small boxes `rounded-lg`, pills round. Page titles carry their nav icon (`TitleIcon`).
- **Dialogs**: give the backdrop `.modal-backdrop` and the panel `.modal-panel` (bottom sheet on phones, fade-in on laptop). Anything opened from inside the navbar or bottom bar must render through a portal -- their `backdrop-filter` would otherwise trap `position: fixed`.
- **Deleting**: use `useUndo().deleteWithUndo(...)` (hide now, delete after the snackbar) rather than `window.confirm`, except for whole lists/templates. Pages that should refresh when background revalidation brings new data call `useRevalidate(reload)`.
- **Dark mode**: write normal light classes; `index.css` remaps light neutrals/tints under `:where(.dark)` (plain CSS, not `@layer`, so explicit `dark:*` classes still win).
- **Icons**: Phosphor, imported per icon (`@phosphor-icons/react/dist/csr/<Name>`) so only used icons are bundled; icons picked in the icon picker are loaded one file at a time via `utils/phosphorLibrary.js` (`loadPhosphorIcon`, backed by the lazy `import.meta.glob` map in `utils/phosphorIconLoaders.js`) -- never import the package index (`@phosphor-icons/react`), or the whole ~6 MB library ends up shared with every icon chunk. Curated sets live in `components/icons/` (`taskIcons`, `categoryIcons`, `uiIcons`, …); avatars via `MemberAvatar`.
- After editing `tailwind.config.js`, restart `npm run dev` — Vite doesn't pick the config change up while running.

### UI audit (screenshots + layout checks)

`frontend/scripts/ui-audit.mjs` (Playwright) opens every page and the main dialogs at phone (390px) and laptop (1440px) width, saves full-page screenshots and reports text overflowing buttons, off-center icons, unpadded filled buttons, off-screen elements, horizontal scroll and low text contrast:

```bash
cd frontend
npx playwright install chromium   # once
node scripts/ui-audit.mjs <tokens.json> <outDir> [light|dark]
```

Both dev servers must be running. `tokens.json` is `{"access": "...", "refresh": "..."}` for a local user, e.g. minted with `RefreshToken.for_user(...)` in `python manage.py shell` (no password needed).

## 🐛 Debugging

**Backend logs**: `python manage.py runserver`
**Frontend logs**: Browser console (F12)
**Raspberry Pi logs**: `sudo journalctl -u gunicorn -f`

## 📦 Deployment Workflow

Run from the laptop (Windows PowerShell), **never** on the Pi itself — its 1GB RAM can't handle a Vite build alongside Django/Gunicorn/Nginx:

```powershell
.\deploy.ps1
```

This builds the frontend locally, backs up the Pi's database, pulls the backend code via git, scp's the built `dist/` over, then runs `pip install`, `migrate`, `collectstatic`, and restarts Gunicorn on the Pi. See [DEPLOYMENT.md](DEPLOYMENT.md) for the full setup.

## ⚙️ Configuration

Environment variables (create `.env` in backend/, see `.env.example` for the full list):
```
DEBUG=True
SECRET_KEY=your-secret-key-here
DATABASE_URL=sqlite:///db.sqlite3
ALLOWED_HOSTS=localhost,127.0.0.1
CORS_ALLOWED_ORIGINS=http://localhost:3000

# Notifications -- optional, see DEPLOYMENT.md
EMAIL_HOST=...
VAPID_PUBLIC_KEY=...
VAPID_PRIVATE_KEY=...

# Nightly backups -- Pi only, see DEPLOYMENT.md section 13
BACKUP_DIR=/mnt/fritz-nas/husehold-backups
BACKUP_KEEP=7
BACKUP_ALERT_EMAILS=...
```

## 🔗 External Services

All optional except DuckDNS/Let's Encrypt (needed for Web Push on the deployed Pi). Full setup steps for each are in [DEPLOYMENT.md](DEPLOYMENT.md).

| Service | Used for | Env vars |
|---|---|---|
| **Brevo** (SMTP) | Sending notification emails (task due, planning reminders, ...) | `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` |
| **Web Push** (VAPID) | Browser push notifications -- keys generated locally (`manage.py generate_vapid_keys`), no third-party account needed | `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_ADMIN_EMAIL` |
| **DuckDNS + Let's Encrypt** | A trusted hostname/HTTPS cert for the Pi (needed for devices, e.g. MDM-managed phones, that block self-signed certs) -- not app config, set up directly on the Pi (see DEPLOYMENT.md) | *(none -- Pi-side only)* |
| **Google Calendar API** (OAuth) | One-way, read-only sync of a shared calendar into the weekly plan overlay | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `FRONTEND_URL` |
| **Anthropic (Claude API)** | Shopping list categorization fallback, category/unit/kind for new catalogue entries (one call), ingredient cleanup suggestions, plus recipe import extraction (photo/paste-text/URL/social) -- skipped entirely if unset | `ANTHROPIC_API_KEY` |
| **FritzBox NAS** (SMB) | Target for the nightly backups -- the FritzBox's internal storage (or a USB stick on it), mounted on the Pi via `cifs` with a NAS-only FritzBox user | `BACKUP_DIR`, `BACKUP_KEEP`, `BACKUP_ALERT_EMAILS` |
| **OpenAI (Whisper API)** | Audio transcription for social media (video) recipe import -- also needs `ffmpeg` installed on the server; skipped entirely if unset | `OPENAI_API_KEY` |

## 📚 Learn More

- [Django Documentation](https://docs.djangoproject.com/)
- [React Documentation](https://react.dev/)
- [REST Framework](https://www.django-rest-framework.org/)
- [Raspberry Pi Docs](https://www.raspberrypi.com/documentation/)

## 📄 License

MIT License - feel free to use for personal projects

## 🤝 Contributing

This is a personal household project. Feel free to fork and customize!
