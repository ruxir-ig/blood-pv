BLOOD ?= blood
# Whole-program optimization starts faster, but needs LLVM's linker.
LTO ?= $(if $(shell command -v ld.lld),full,off)

.PHONY: build test check clean

build:
	$(BLOOD) build blood_pv.main --lto $(LTO) -o ./blood-pv

test: check build
	$(BLOOD) test
	python3 -B -m unittest discover -s tests

check:
	$(BLOOD) check
	$(BLOOD) lint

clean:
	rm -f ./blood-pv
