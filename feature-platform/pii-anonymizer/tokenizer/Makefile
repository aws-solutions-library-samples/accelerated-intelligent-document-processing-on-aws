# SAM `BuildMethod: makefile` target for the PII tokenizer hook. Pillow publishes
# no `manylinux2014_aarch64` wheel, the single tag SAM's PythonPipBuilder asks
# for, so both tags are named explicitly; see ../hook/Makefile for the full
# rationale. Keep the two in sync.

PYTHON ?= python3

build-PiiTokenizerFunction:
	cp handler.py "$(ARTIFACTS_DIR)/"
	cp -r pii_tokenize "$(ARTIFACTS_DIR)/"
	find "$(ARTIFACTS_DIR)/pii_tokenize" -name __pycache__ -type d -prune -exec rm -rf {} +
	$(PYTHON) -m pip install \
		--requirement requirements.txt \
		--target "$(ARTIFACTS_DIR)" \
		--platform manylinux2014_aarch64 \
		--platform manylinux_2_28_aarch64 \
		--python-version 3.12 \
		--implementation cp \
		--only-binary=:all: \
		--no-compile \
		--upgrade
