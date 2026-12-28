# DailyNotes

Notes you can talk to, part of the Daily suite: capture by voice or text, to-dos with due dates, answers from your notes with citations,
an event for every change, and a morning digest on the Daily Tasks dashboard. Version 1a. Design: `Docs/` (open `Docs/index.html`).

Live (behind the website's Sign in): https://ffjconsultingllc.com/docs2/dailynotes/

## Run the tests

```bash
python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest                                       # 16 tests, no AWS
ORIGIN_SECRET=$(terraform -chdir=terraform/dailynotes output -raw origin_secret) \
  AWS_PROFILE=website-deploy .venv/bin/python -m pytest tests/live -m live -o addopts=""   # 6 live tests on AWS
```

## Where things are

| Path | What |
|---|---|
| `src/dailynotes/store.py` | Notes, checklists, to-dos, soft delete, exactly-once inbox |
| `src/dailynotes/agent.py` | Capture (files a thought as note or to-do), search, answers with citations |
| `src/dailynotes/handlers.py` | Lambdas: API, outbox (changes to suite events), inbox (events to to-dos), digest (dailytask/1) |
| `src/dailynotes/aws.py` | DynamoDB, Bedrock, SSM settings, the event bus |
| `web/` | The page (React, Vite) |
| `terraform/dailynotes/` | The stack (work2), registered in Costaware as protected |
| `scripts/publish-web.py` | Build and upload the page (`--push`) |

## Deploy

```bash
cd terraform/dailynotes && env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY terraform apply
cd ../.. && python3 scripts/publish-web.py --push
```

The API is reached only through CloudFront (`/docs2/dailynotes/api/*`, the same sign-in gate as `/docs2*`); the behavior is set up by
`infra/dailynotes/cloudfront_api_behavior.py` in the website repo.
