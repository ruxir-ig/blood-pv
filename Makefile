BLOOD ?= blood

.PHONY: build test check clean

build:
	$(BLOOD) build blood_pv.main --lto full -o ./blood-pv

test: check build
	$(BLOOD) test
	python3 -B -m unittest discover -s tests

check:
	$(BLOOD) check
	$(BLOOD) lint

clean:
	rm -f ./blood-pv
