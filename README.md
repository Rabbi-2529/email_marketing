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

Tests: `venv\Scripts\python manage.py test`

## Rules for company data

- Inherit from `CompanyOwnedModel`. The project refuses to start if a model has no owner.
- Use `Model.objects`. It returns only the active company's rows, and none if there is no company.
- List staff with `User.members`, not `User.objects`.
- In background jobs and commands, wrap the work in `company_context(company)`.
- `all_objects` and `bypass_company()` are for the root console only.
- Raw SQL is not protected by any of this. Do not use it for company data.

## Adding a page

1. In `urls.py`, wrap the view in `company_page("permission")`, `root_only`, `signed_in` or
   `public` from `apps/core/access.py`. Tests fail for a page without one.
2. Add it to `apps/core/menu.py` with the same permission.
3. For lists, subclass `TableView` and include `ui/table.html`. For forms, include `ui/form.html`.

## Colours

All colours come from `apps/branding/palettes.py`, as CSS variables such as `var(--main)`. Never
write a colour in a template, stylesheet or script: a test refuses it.
