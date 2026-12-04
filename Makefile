.PHONY: up down reset logs test test-unit lint dataset bundle benchmark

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

lint:
	cd backend && ruff check .
	cd frontend && npx tsc --noEmit

dataset:
	@echo "dataset generator not implemented yet (M2)"

bundle:
	@echo "1000-page bundle generator not implemented yet (M15)"

benchmark:
	@echo "benchmark runner not implemented yet (M15)"
