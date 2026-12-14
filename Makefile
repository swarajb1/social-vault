.DEFAULT_GOAL := help
.PHONY: help install download insta-saved-download insta-login-download insta-saved-page-download insta-collect insta-unsave insta-unsave-list insta-move-links test

SAVED := private_data/saved-posts/instagram
LIMIT ?= 10
SCROLLS ?= 5
COUNT ?= 200

help: ## Show this help (public posts only; Facebook: reels only)
	@grep -E '^[a-z-]+:.*## ' $(firstword $(MAKEFILE_LIST)) | awk -F ':.*## ' '{n[NR] = $$1; d[NR] = $$2; if (length($$1) > w) w = length($$1)} END {for (i = 1; i <= NR; i++) printf "  make %-*s  %s\n", w, n[i], d[i]}'

install: ## Install dependencies with Poetry
	poetry install

download: ## Download every link in private_data/links.txt
	poetry run public-reels download

insta-saved-download: ## Download and mark saved Instagram links (LIMIT=10 or all, RETRY=1)
	poetry run public-reels download --links $(SAVED)/links.txt --status $(SAVED)/status.csv \
		--limit "$(LIMIT)" $(if $(filter 1,$(RETRY)),--retry-failed)

insta-login-download: ## LOGS IN, downloads, UNSAVES (LIMIT=10 or all, PREVIEW=1, FILE=links file)
	poetry run saved-posts instagram download --limit "$(LIMIT)" $(if $(PREVIEW),--preview) \
		$(if $(FILE),--links "$(FILE)")

insta-saved-page-download: ## LOGS IN, walks saved posts with the right arrow: download (public, 1 retry, then logged in), UNSAVE (LIMIT=10)
	poetry run saved-posts instagram saved-download --limit "$(LIMIT)"

insta-collect: ## Log in, add saved post links to the saved links file (SCROLLS=5 or all)
	poetry run saved-posts instagram collect --scrolls "$(SCROLLS)"

insta-unsave: ## UNSAVES downloaded posts, link by link (LIMIT=10 or all, PREVIEW=1 only lists)
	poetry run saved-posts instagram unsave --limit "$(LIMIT)" $(if $(PREVIEW),--preview)

insta-unsave-list: ## Lists every downloaded link still to unsave (no Chrome, nothing changed)
	poetry run saved-posts instagram unsave --limit all --preview

insta-move-links: ## Moves the last Instagram links of saved_posts_original.txt to the saved links file (COUNT=200)
	poetry run public-reels move-links --from private_data/saved_posts_original.txt --links $(SAVED)/links.txt \
		--status $(SAVED)/status.csv --count "$(COUNT)"

test: ## Run the offline checks
	poetry run python tests/test_core.py
	poetry run python tests/test_saved_posts.py
