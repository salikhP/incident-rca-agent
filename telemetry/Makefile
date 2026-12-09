PY ?= .venv/bin/python
GO ?= go

.PHONY: mock test collector integration clean

mock:
	$(PY) tools/mock_data.py --out data && $(PY) -m rca_telemetry.convert --data data && $(PY) -m rca_telemetry.quality --data data

test:
	$(PY) -m pytest -q
	cd collector && $(GO) vet ./... && $(GO) test -race ./...

collector:
	cd collector && $(GO) build -o collector .

integration:
	$(PY) tools/integration_collector.py

clean:
	rm -rf data collector/collector .pytest_cache
