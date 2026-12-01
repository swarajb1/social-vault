.DEFAULT_GOAL := help
.PHONY: help install download insta-saved-download insta-collect insta-unsave list test

SAVED := private_data/saved-posts/instagram
LIMIT ?= 10
SCROLLS ?= 5

help: ## Show this help (public posts only; Facebook: reels only)
	@grep -E '^[a-z-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk -F ':.*## ' '{printf "  make %-21s %s\n", $$1, $$2}'

install: ## Install dependencies with Poetry
	poetry install

download: ## Download every link in private_data/links.txt
	poetry run public-reels download

insta-saved-download: ## Download and mark saved Instagram links (LIMIT=10 or all, RETRY=1)
	poetry run public-reels download --links $(SAVED)/links.txt --status $(SAVED)/status.csv \
		--limit "$(LIMIT)" $(if $(filter 1,$(RETRY)),--retry-failed)

insta-collect: ## Log in, add saved post links to the saved links file (SCROLLS=5 or all)
	poetry run saved-posts instagram collect --scrolls "$(SCROLLS)"

insta-unsave: ## Log in, preview what could be unsaved; clicks nothing (SCROLLS=5 or all)
	$(if $(APPLY),$(error Unsaving is not built yet. Run without APPLY to preview))
	poetry run saved-posts instagram unsave --scrolls "$(SCROLLS)"

list: ## List saved posts
	poetry run public-reels list

test: ## Run the offline checks
	poetry run python tests/test_core.py
	poetry run python tests/test_saved_posts.py
