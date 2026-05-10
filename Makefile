.PHONY: build start stop kill logs restart

build:
	docker compose build

start:
	docker compose up -d

stop:
	docker compose stop

kill:
	docker compose down -v

logs:
	docker compose logs -f

restart:
	docker compose restart
