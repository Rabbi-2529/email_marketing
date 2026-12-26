# Email Marketing SaaS: project plan

A multi-company bulk email platform, built entirely in Python and Django.
Root (the platform owner) creates packages and companies. Each company manages its
own contacts, templates, campaigns, branding and API keys, and never sees another company's data.

## 1. Who uses it

| Role | Can do |
|---|---|
| Root | Packages, companies, payments, sending servers, suspend a company, platform reports |
| Company owner | Everything in their company: staff, billing, branding, domains, API keys |
| Manager | Contacts, templates, campaigns, automations, reports |
| Editor | Templates and draft campaigns; cannot send |
| Viewer | Reports only |

## 2. Technology

| Part | Choice |
|---|---|
| Backend | Python 3.12, Django 5.2 LTS |
| API | Django REST Framework, drf-spectacular for the docs page |
| Database | PostgreSQL |
| Queue and schedule | Celery with Redis |
| Panel | Django templates, HTMX, Select2, DataTables (server-side), FullCalendar, Chart.js |
| Email builder | Our own block builder. Django draws every email as tables with inline styles, because Outlook needs that (this replaced GrapesJS in Phase 6) |
| Sending | Adapter layer: Amazon SES first, any SMTP server second |
| Server | Ubuntu, Nginx, Gunicorn, HTTPS |

The panel is custom, not Django admin. JavaScript is used only in the browser, for the
builder, tables and charts.

## 3. Django apps

| App | Holds |
|---|---|
| `core` | Company isolation, base models, UI kit |
| `accounts` | Users, roles, permissions, login activity |
| `companies` | Company, status, settings |
| `billing` | Package, Subscription, Invoice, Payment, UsageCounter |
| `console` | Root panel |
| `branding` | Colour sets, logo, fonts |
| `contacts` | Contact, List, Tag, Segment, custom fields, import, Suppression |
| `sending` | Domain, sender address, provider adapters, throttling |
| `templates_lib` | Email templates, saved blocks |
| `campaigns` | Campaign, Recipient, schedule, A/B test |
| `tracking` | Open, click, bounce, complaint, unsubscribe events |
| `automations` | Workflow, step, enrolment |
| `api` | API keys, REST endpoints, webhooks |
| `reports` | Dashboards, exports |

## 4. Rules that apply everywhere

1. Every company-owned record carries a company. With no company set, a query returns nothing
   and a save fails.
2. Package limits are checked on the server in one place, for both the panel and the API.
3. Each recipient is one row with a unique key, so a restarted job never sends the same email twice.
4. No colour is hard-coded in a template or stylesheet. All colours come from the branding engine.
5. Unsubscribed, bounced and complaining addresses are blocked at send time, for every send route.
6. Passwords and provider keys are encrypted. API keys are stored as hashes and shown once.

## 5. Packages (root controls all of it)

Root can create, edit, hide or retire any package. Editing one does not change existing
subscribers until they renew. Example values, to be replaced with your own prices:

| Limit | Free | Starter | Business | Enterprise |
|---|---|---|---|---|
| Emails per month | 1,000 | 15,000 | 50,000 | Custom |
| Contacts | 500 | 5,000 | 25,000 | Custom |
| Staff users | 1 | 3 | 10 | Custom |
| Sending domains | 1 | 1 | 5 | Custom |
| Automations | No | 3 | Unlimited | Unlimited |
| API and webhooks | No | Yes | Yes | Yes |
| A/B testing | No | No | Yes | Yes |
| Remove our footer brand | No | No | Yes | Yes |

Root can also override a single limit for a single company.
Company states: trial, active, grace, expired (read-only, no sending), suspended.

## 6. Design

### Panel colour sets

| Name | Sidebar | Main colour | Soft tint | Page |
|---|---|---|---|---|
| Postal (default) | `#14213D` | `#C2410C` | `#FDEBE1` | `#F6F7FA` |
| Lagoon | `#0B3B40` | `#0F766E` | `#DDF3EF` | `#F4F9F8` |
| Orchard | `#23351F` | `#A15C07` | `#FBEFD3` | `#F8F8F2` |
| Plum | `#3B1535` | `#B0246B` | `#FBE4EF` | `#FAF6F9` |
| Graphite | `#1F2328` | `#1D5FBF` | `#E2ECFB` | `#F5F6F8` |

- A company picks a set or enters its own colours. Logo, name, font and corner style are also theirs.
- Text contrast is checked when saving, so a poor choice cannot make the panel unreadable.
- Light and dark mode. Works on phones.
- Green, amber and red are kept for status only: delivered, warning, failed.

### Email types

Newsletter, offer, product launch, welcome, event invitation, order update, abandoned cart,
feedback request, festival greeting, re-engagement, announcement and plain text.

- Each starts in the company's own colours and logo, then every block can be changed.
- Blocks: header, hero, text, image, button, product grid, coupon, countdown, video link, social, footer.
- Dynamic content: `{{first_name}}`, custom fields, fallback values, and blocks shown only to a chosen segment.
- Preview on desktop, phone and dark mode, plus a test send.

## 7. API

Base path `/api/v1/`, with an API key per company, permission scopes and rate limits.

| Endpoint | Use |
|---|---|
| `POST /messages` | Send one email, such as an order update |
| `POST /messages/batch` | Send many personalised emails in one call |
| `GET /messages/{id}` | Delivery status |
| `/contacts`, `/lists`, `/tags`, `/segments` | Manage the audience |
| `POST /contacts/import` | Bulk upload, processed in the background |
| `/templates` | List and render templates |
| `/campaigns`, `POST /campaigns/{id}/send` | Create, schedule and send |
| `GET /campaigns/{id}/stats` | Results |
| `GET /usage` | Package usage left |
| `/webhooks` | Signed events: delivered, opened, clicked, bounced, complained, unsubscribed |

An `Idempotency-Key` header prevents double sending when a client retries.
Root has a separate API, with its own keys, to create companies and assign packages.

## 8. Phases

Each phase ends with tests passing and a browser check before the next begins.

| # | Phase | Finished when |
|---|---|---|
| 0 | Foundation: project, settings, company isolation, custom user | Tests prove one company cannot read another's data |
| 1 | Login, roles, panel layout, UI kit | Each role sees only its own menu and pages |
| 2 | Branding engine: colour sets, logo, dark mode | Changing a colour updates the whole panel |
| 3 | Root panel: packages, companies, limits, payments | Root creates a package and a company, and its owner can log in |
| 4 | Contacts: lists, tags, custom fields, CSV/Excel import, segments, suppression | 100,000 contacts import in the background with an error report |
| 5 | Domains and sending: SPF, DKIM, DMARC check, SES and SMTP | A verified domain sends a real test email |
| 6 | Email builder and the 12 template types | An email is built without code and looks right in Gmail and Outlook |
| 7 | Bulk campaigns: queue, schedule, calendar, pause, resume, throttle | 50,000 emails go to a test server with no duplicates after a forced restart |
| 8 | Tracking: open, click, bounce, complaint, one-click unsubscribe | Events appear on the campaign and bad addresses are blocked |
| 9 | Reports and dashboards, Excel and PDF export | Company and root dashboards match the raw events |
| 10 | Public API, webhooks, documentation page | An outside script sends an email and receives its webhook |
| 11 | Automations: welcome series, birthday, abandoned cart, A/B test | A new contact moves through a multi-step series |
| 12 | Public website, self-signup, online payment, Bangla and English | A visitor signs up, pays and sends |
| 13 | Security review, load test, backups, server deployment | Live over HTTPS with a tested restore |

First sellable version: phases 0 to 8. Phase 10 follows if API customers come first.

## 9. Keeping emails out of spam

- Gmail and Yahoo expect bulk senders to have SPF, DKIM, DMARC and one-click unsubscribe, and to
  keep spam complaints below 0.3%. The platform enforces the setup and watches the rate.
- Marketing email and order email use separate sending streams.
- New domains warm up slowly, with a daily limit that rises automatically.
- Imports require a statement of consent. Bought lists are not allowed.
- A company is paused automatically when bounces or complaints pass the limit, so one bad sender
  cannot damage the others.
- Open rates are approximate, because Apple Mail and others load images automatically. Reports lead with clicks.

## 10. Decisions still open

1. Sending provider: SES (recommended) or your own SMTP server.
2. Product name and main domain.
3. Package prices and currency.
4. Payment gateway: bKash, SSLCommerz, Stripe or manual.
