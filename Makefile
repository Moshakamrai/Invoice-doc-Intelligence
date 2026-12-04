.PHONY: up down reset logs test test-unit test-eval lint dataset bundle benchmark

up:
	docker compose up --build -d

down:
	docker compose down

reset:
	docker compose down -v
	docker compose up --build -d

logs:
	docker compose logs -f backend worker-cpu worker-io

test:
	docker compose exec backend pytest /app/tests -q

test-unit:
	cd backend && pytest tests/unit -q

test-eval:
	pytest eval/tests -q

lint:
	cd backend && ruff check .
	cd eval && ruff check . --config ../backend/pyproject.toml
	cd frontend && npx tsc --noEmit

dataset:
	python -m eval.generate_dataset --seed 42 --out data/eval

bundle:
	@echo "1000-page bundle generator not implemented yet (M15)"

benchmark:
	@echo "benchmark runner not implemented yet (M15)"
