.PHONY: install run test demo
install: ; pip install -r requirements.txt
run:     ; uvicorn app.main:app --reload
test:    ; python -m unittest discover -s tests -v
demo:    ; python scripts/demo.py
