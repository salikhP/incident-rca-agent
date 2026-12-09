PY ?= .venv/bin/python
GO ?= go

.PHONY: mock test collector integration clean final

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

# Финальная сборка реального датасета: make final DATA=data_real
DATA ?= data_real
final:
	$(PY) -m rca_telemetry.convert --data $(DATA)
	$(PY) -m rca_telemetry.quality --data $(DATA) --min-records 1000000
	$(PY) tools/quality_report.py --data $(DATA) --min-records 1000000
