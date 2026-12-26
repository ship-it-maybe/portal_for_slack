SCB_PYTHON ?= poetry run python

typecheck:
	poetry run mypy --config-file=pyproject.toml

lint:
	poetry run ruff check .

devserver:
	$(SCB_PYTHON) manage.py runserver --noreload

collectstatic:
	$(SCB_PYTHON) manage.py collectstatic --noinput

.PHONY: bolt
bolt:
	PYTHONPATH=. $(SCB_PYTHON) run.py

admin:
	$(SCB_PYTHON) -m gunicorn core.wsgi:application -b 0.0.0.0:8080 --workers 2 --timeout 60 --access-logfile - --error-logfile -

celery-worker:
	$(SCB_PYTHON) -m celery -A core.celery worker -l WARNING -P gevent --concurrency=4 --without-gossip --without-mingle

celery-ping:
	$(SCB_PYTHON) -m celery -A core.celery inspect ping -d celery@$$HOSTNAME

celery-scheduler:
	$(SCB_PYTHON) -m celery -A core.celery beat -l WARNING -S core.services.beat_scheduler.HeartbeatRedBeatScheduler

healthcheck:
	$(SCB_PYTHON) manage.py healthcheck

HEARTBEAT_MAX_AGE ?= 180

alive-worker:
	@test $$(( $$(date +%s) - $$(stat -c %Y $${HEARTBEAT_WORKER_FILE:-/tmp/scb-worker-alive} 2>/dev/null || echo 0) )) -lt $(HEARTBEAT_MAX_AGE)

alive-beat:
	@test $$(( $$(date +%s) - $$(stat -c %Y $${HEARTBEAT_BEAT_FILE:-/tmp/scb-beat-alive} 2>/dev/null || echo 0) )) -lt $(HEARTBEAT_MAX_AGE)

healthcheck-live:
	$(SCB_PYTHON) manage.py healthcheck --liveness

test:
	poetry run pytest -v

migrate:
	@n=1; while true; do \
		out=$$($(SCB_PYTHON) manage.py migrate 2>&1); rc=$$?; \
		echo "$$out"; \
		if [ $$rc -eq 0 ]; then break; fi; \
		if echo "$$out" | grep -qE "RuntimeError|ImproperlyConfigured"; then \
			echo "migrate: fatal configuration error, not retrying" >&2; exit 1; \
		fi; \
		if [ $$n -ge 10 ]; then echo "migrate: giving up after $$n attempts" >&2; exit 1; fi; \
		echo "migrate: attempt $$n failed, retrying in 15s" >&2; \
		n=$$((n+1)); sleep 15; \
	done; \
	$(SCB_PYTHON) manage.py ensure_superuser

makemigrations:
	$(SCB_PYTHON) manage.py makemigrations
