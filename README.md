# Email Marketing

Multi-company bulk email platform in Django. The full plan is in [docs/PLAN.md](docs/PLAN.md).

## Run it locally (Windows)

```powershell
py -3.12 -m venv venv
venv\Scripts\pip install -r requirements\dev.txt
copy .env.example .env      # then set SECRET_KEY
venv\Scripts\python manage.py migrate
venv\Scripts\python manage.py createsuperuser   # creates root
venv\Scripts\python manage.py runserver 8010
```

Demo accounts for every role: set `DEMO_PASSWORD` in `.env`, then run
`venv\Scripts\python manage.py seed_demo`.

Imports and campaigns run in the background, so keep a worker open in a second terminal:

```powershell
venv\Scripts\python -m celery -A config worker -P solo -l INFO
```

Without `REDIS_URL` the jobs wait as files in `.queue`, which is for local use only. Production
needs Redis and PostgreSQL. On Linux, leave out `-P solo`.

`seed_demo` also adds a local mail server. Start it to see test emails in the terminal:

```powershell
venv\Scripts\python -m aiosmtpd -n -l 127.0.0.1:2525
```

Scheduled campaigns need the timer too, in a third terminal. In production it also rechecks every
domain's DNS each night. Run exactly one:

```powershell
venv\Scripts\python -m celery -A config beat -l INFO
```

Tests: `venv\Scripts\python manage.py test`

## Rules for company data

- Inherit from `CompanyOwnedModel`. The project refuses to start if a model has no owner.
- Use `Model.objects`. It returns only the active company's rows, and none if there is no company.
- List staff with `User.members`, not `User.objects`.
- In background jobs and commands, wrap the work in `company_context(company)`.
- `all_objects` and `bypass_company()` are for the root console only.
- Raw SQL is not protected by any of this. Do not use it for company data.

## Contacts

- Send only to `Contact.objects.sendable()` or `segments.people(...).sendable()`. Both leave out
  everyone who unsubscribed, bounced, complained or was blocked.
- Block addresses with `contacts.services.block()`. The block outlives the contact.
- Write background jobs with `@company_job` (`apps/core/jobs.py`). A job can run twice after a
  crash, so save its progress in the same transaction as its work, as `importer.py` does.
- Uploaded contact files go to `private/`, never `media/`, and are deleted after the import.

## Sending

- Root adds mail services under Sending servers. Each domain keeps the one it was added with.
- Every single email goes through `sending.mail.send_message()`, which checks the package, the
  domain, the blocked list and the monthly allowance. Do not call a provider directly.
- Passwords and signing keys use `EncryptedTextField`. Never put them in a page or a log.

## Email designs

- A design is a list of blocks saved as JSON. `templates_lib/blocks.py` says what each block holds and
  cleans it; `render.py` draws it. The builder makes its forms from the same list, so a new block
  needs an entry in `BLOCKS` and a method of the same name in `render.py`.
- Colours and the logo are read from the company's branding when the email is drawn, not saved in it.
- `Draft(...).compile()` once per campaign, then `.fill(values, segments)` once per person.
- `SITE_URL` goes into picture and countdown addresses, so it must be reachable from the internet.
- `unsubscribe_url` leads to an example page in previews and test emails.

## Campaigns

- `campaigns/engine.py` sends them, and its first lines are the rules that stop anyone from getting
  an email twice. Read them before changing it.
- Each person is a `Recipient` row. A row found in `sending` after a crash becomes `unsure` and is
  never sent again, because that email may have left.
- `services.approve()` copies the design into the campaign. Later changes to the design do not
  reach emails that were already approved.
- A `SendError` kind decides what follows: go on, try this person later, wait, or pause.
- `CAMPAIGN_LANES` (4) is how many workers one campaign may use at once. Run at least that many.
- Speed is limited per campaign, per sending server, and per new domain (`sending/warmup.py`).

## Send Email page

- `/app/send/` is the quick way to send: sender, people, subject, text, one button. It makes an
  ordinary campaign, so every rule of the engine holds (`campaigns/compose*.py`).
- People who are typed, uploaded or on the team are kept with the campaign (`is_direct`), not added
  to the contacts. The columns of a Dynamic Email file are kept per person in `Recipient.values`.
- What is written there is stored as an `EmailTemplate` with `is_quick`, hidden from Templates.

## Automations and A/B tests

- `apps/automations`: an `Automation` has a trigger and `Step`s; a `Journey` is one person going
  through it. `engine.run()` works once a minute (the timer) and moves everyone who is due.
- An email step sends nothing itself. It adds the person to a hidden campaign (`is_auto`), so
  limits, speed, tracking, unsubscribes and the brake are those of `campaigns/engine.py`.
- `Recipient.turn` lets the same person get the same email for the next birthday or cart, and still
  never twice for one.
- Carts and own events come in through `POST /api/v1/events`: `cart_updated` starts the wait again,
  `order_placed` ends it.
- Steps can only change while the automation is off. Changed emails go out after "Use the new
  version".
- New ready-made automations go in `recipes.py`.
- An A/B test is part of a campaign: `engine.split_test` picks the test group, and
  `_choose_winner` gives the rest the better version.

## Tracking and returned emails

- `/c/` counts a click and goes on to the real page, `/o/` is the invisible picture, `/u/` is the
  unsubscribe page. Every address holds a signed code for one recipient (`campaigns/links.py`).
- `Event` keeps the first time only. Repeats raise the counters on `Recipient`. Virus scanners and
  Apple's automatic picture loading are saved as `is_machine` and left out of the figures.
- Root sets up "Returned emails" per sending server: a mailbox read over IMAP every five minutes, or
  Amazon SNS for SES. The mailbox is opened read-only.
- Only addresses that will never work are blocked. A full mailbox is not. `events.is_gone()` decides.
- `events.check_health()` puts a `Hold` on a company above 5% bounces or 0.3% spam reports, after 100
  emails. Only root can lift it, on the company's page.
- All of this needs the worker, the timer and a public `SITE_URL`.

## Reports

- Every figure is about the emails *sent in the chosen period*, whenever people reacted
  (`apps/reports/figures.py`). The page, the Excel file and the PDF start from the same
  `company_report()`, so they cannot disagree.
- Charts are plain columns worked out in `apps/reports/charts.py` and drawn with the company's
  main colour. One chart shows one measure.
- PDFs use fonts already on the computer. Windows has a Bangla one. On Ubuntu run
  `apt install fonts-noto-core`, or set `PDF_FONTS`. Without any font, only Latin letters show.

## API and webhooks

Companies whose package includes the API make keys under **API** in the panel. The documentation is at `/api/docs/`, made from the code, so describing a call where it is written is enough.

- `apps/api/`: one file per subject, `urls.py` lists every address. Wrap each with `api(...)` and give it `scopes`. The tests open every documented address without a key, without permission and from another company, and run every example.
- Single emails (`POST /api/v1/messages`) are taken in at once and sent by a worker. They keep to the server's pace and count for the package, but skip a new domain's daily warm-up limit. A blocked address is refused here too.
- An email is never sent twice: if we cannot know whether the server took it, it becomes "Not sure" and stays that way. `Idempotency-Key` does the same for a repeated request.
- `apps/webhooks/`: call `notify(kind, data, hooks)` inside the transaction that records the event. Webhooks may only go to public addresses.
- Root has a separate API, with its own keys, for creating companies and giving packages.
- `API_PER_MINUTE` (600) is how many requests one key may make.
- In production give single emails and webhooks a worker of their own, so a big campaign never delays them: `celery -A config worker -Q quick` beside `celery -A config worker -Q celery`. Without `-Q`, a worker does both.

## Website, sign-up and payment

`/` is the public website, with the prices of the public packages. `/signup/` lets a visitor open
an account: nothing is stored until they use the link in the email, and then they get a trial.

| Setting in `.env` | Meaning |
|---|---|
| `SIGNUP_OPEN=False` | Only root makes companies |
| `TRIAL_DAYS`, `TRIAL_EMAILS` | How long a trial is, and how many emails a month it may send |

Companies pay under Settings, Package. Root decides how under Payments, How companies pay:

- **Online** needs an SSLCommerz store ID and password. They are stored encrypted. Keep "Test store"
  on until a sandbox payment has worked. SSLCommerz must be able to reach `SITE_URL`.
- **By hand**: the customer sends money and types the transaction number, root confirms it.

A payment counts only when SSLCommerz itself says so, for our number, amount and currency. What a
browser or a notice claims is never believed. Lost answers are asked for again every ten minutes.

## Languages

The website, sign-in, menu, dashboard, Send Email and Package are in English and Bangla. The other
pages are in English. To add texts, mark them with `{% translate %}`, put the Bangla in
`locale/bn/LC_MESSAGES/django.po`, then run `python manage.py build_bangla`. A test fails when a
marked text has no Bangla.

## Running it on a server

[docs/SERVER.md](docs/SERVER.md) has the steps: `deploy/install.sh` sets up a clean Ubuntu 24.04,
`update.sh` brings a new version, `backup.sh` runs every night, `test-restore.sh` proves every week
that the backup works, and `restore.sh` puts one back. `deploy/load_test.py` measures the speed.

## Safety

- `tests/test_abuse.py` keeps what the review before launch found from coming back.
- Root sets the name and logo of the whole service under Name and logo (`branding.Application`);
  use `product_name()` or `{{ product_name }}`, never `settings.PRODUCT_NAME`.
- Text of strangers is read in one pass (`plain_text`, `typed`), and details filled into an email
  may add 1 MB at most (`MOST_FILLED`).
- `apps/core/limits.py`: `too_often()` for anything that sends email to an address somebody typed,
  `plain_name()` for names that end up in emails we send ourselves.
- `{{unsubscribe_url}}` may only be a whole link. Inside another address, that address would learn it.
- `SafetyHeadersMiddleware` lists which scripts pages may load. A new CDN file must be added there.

## Adding a page

1. In `urls.py`, wrap the view in `company_page("permission")`, `root_only`, `signed_in` or
   `public` from `apps/core/access.py`. Tests fail for a page without one.
2. Add it to `apps/core/menu.py` with the same permission.
3. For lists, subclass `TableView` and include `ui/table.html`. For forms, include `ui/form.html`.

## Colours

All colours come from `apps/branding/palettes.py`, as CSS variables such as `var(--main)`. Never
write a colour in a template, stylesheet or script: a test refuses it.
