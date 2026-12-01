.DEFAULT_GOAL := help
.PHONY: help install download list test

help: ## Show this help (public reels only)
	@grep -E '^[a-z]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk -F ':.*## ' '{printf "  make %-10s %s\n", $$1, $$2}'

install: ## Install dependencies with Poetry
	poetry install

download: ## Download every link in private_data/links.txt
	cd public-reels && poetry run public-reels download

list: ## List saved reels
	cd public-reels && poetry run public-reels list

test: ## Run the offline checks
	cd public-reels && poetry run python tests/test_core.py
