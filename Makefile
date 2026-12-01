.DEFAULT_GOAL := help
.PHONY: help install download insta-saved-download list test

SAVED := private_data/saved-posts/instagram
LIMIT ?= 10

help: ## Show this help (public posts only; Facebook: reels only)
	@grep -E '^[a-z-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk -F ':.*## ' '{printf "  make %-21s %s\n", $$1, $$2}'

install: ## Install dependencies with Poetry
	poetry install

download: ## Download every link in private_data/links.txt
	poetry run public-reels download

insta-saved-download: ## Download and mark saved Instagram links (LIMIT=10 or all, RETRY=1)
	poetry run public-reels download --links $(SAVED)/links.txt --status $(SAVED)/status.csv \
		--limit "$(LIMIT)" $(if $(filter 1,$(RETRY)),--retry-failed)

list: ## List saved posts
	poetry run public-reels list

test: ## Run the offline checks
	poetry run python tests/test_core.py
