# Contributing

[Open an issue](https://github.com/ship-it-maybe/portal_for_slack/issues/new/choose)
with a small example of the behavior you want to change. For a security
problem, [use the private reporting channel](SECURITY.md).

## Run the tests

Use Python 3.13, Poetry 2.5.3, PostgreSQL 15 and Redis 7. Use disposable
databases. The PostgreSQL role needs permission to create a test database.
The [CI workflow](../.github/workflows/ci.yml) shows the service setup.

In a clean checkout with a dedicated PostgreSQL role and a disposable
Redis instance, set the host, port and credentials for those services.
This example uses the same local service names and credentials as CI.

```sh
export PYTHON_DOTENV_DISABLED=1
export DB_HOST=127.0.0.1 DB_PORT=5432 DB_USER=portal DB_PASSWORD=portal DB_NAME=portal_test
export CELERY_BROKER_URL=redis://127.0.0.1:6379/0 DJANGO_CACHE_URL=redis://127.0.0.1:6379/1
export SECRET_KEY=test SLACK_OAUTH_TOKEN=xoxb-test-token SLACK_APP_TOKEN=xapp-test-token
export SLACK_SIGNING_TOKEN=test-signing-secret
poetry install --no-root
poetry run ruff check .
poetry run mypy --config-file=pyproject.toml
poetry run python manage.py check
poetry run python manage.py makemigrations --check --dry-run
poetry run python manage.py migrate --noinput
poetry run pytest -q
```

Let pytest select `core.settings.test` from [pyproject.toml](../pyproject.toml).
It exercises Russian translations by default. A fresh app starts in English.
Tests use simulated Slack calls. Keep live credentials out of the test shell.

## Check a guide or demo change

Keep the [demo site](../site/index.html) and the instructions it links to
in the same pull request. Run `poetry run pytest -q tests/test_documentation.py`
to check local paths, media, section links and the steps behind setup
links. Follow external links in a browser. Check the FAQ on a phone and a
desktop, and play both videos.

On this repository, [CI](../.github/workflows/ci.yml) updates GitHub Pages
from `site/` after the merged commit passes the Python and image checks.
Edit the source on `main` through a pull request. A direct edit on
`gh-pages` can block the next update.

## Open a pull request

1. Reproduce the problem with a focused test. For routing changes, check a
   shared thread and two separate channels. State which messages each side sees.
2. Update the relevant guide. For user-facing copy, update the [Russian catalog](../core/locale/ru/LC_MESSAGES/django.po)
   and compile it with GNU gettext.

   ```sh
   cd core/locale/ru/LC_MESSAGES
   msgfmt --check-format -o django.mo django.po
   ```

3. Describe the change, tests and any migration, Slack permission or
   configuration changes. Use invented IDs and messages in examples.

[Code of conduct](CODE_OF_CONDUCT.md) · [Code map](ARCHITECTURE.md) · [Back to Portal](../README.md)

