PORT ?= 8099

.PHONY: run stop restart status test shots docker clean
run:      ; bash run.sh start
stop:     ; bash run.sh stop
restart:  ; bash run.sh restart
status:   ; bash run.sh status
test:     ; cd backend && python3 -m pytest -q
docker:   ; docker compose up -d --build
clean:    ; rm -rf backend/data/app.db backend/data/exports/*.xlsx backend/data/exports/*.pdf backend/.pytest_cache
