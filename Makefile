SHELL := /usr/bin/env bash

.DEFAULT_GOAL := help

## help: list targets
.PHONY: help
help:
	@grep -E '^##' $(MAKEFILE_LIST) | sed -E 's/## //'

## plan: check builds.toml and print what it would build and on which runner, as if nothing were published
.PHONY: plan
plan:
	@python3 scripts/builds.py plan --out /dev/null

## test: run the tests of the scripts
.PHONY: test
test:
	python3 -m unittest discover --start-directory test --pattern '*_test.py' --verbose

## lint: actionlint on the workflows and shellcheck on the scripts
.PHONY: lint
lint:
	actionlint
	shellcheck scripts/*.sh
