# Both release profiles expose the same transport boundary. Deployment uses
# locally prepared images through up-prod.
.PHONY: release-bundle-config
RELEASE_CONFIG_FILE ?=
release-bundle-config: ## Resolve every runtime image, including optional services (stdout JSON)
ifneq ($(RELEASE_CONFIG_FILE),)
	@umask 077; mkdir -p $(dir $(RELEASE_CONFIG_FILE)); \
		$(COMPOSE_PROD) --profile '*' config --format json --output '$(RELEASE_CONFIG_FILE)'
	@echo 'Saved private runtime configuration to $(RELEASE_CONFIG_FILE)'
else
	@$(COMPOSE_PROD) --profile '*' config --format json
endif
