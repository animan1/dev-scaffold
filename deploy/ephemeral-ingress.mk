# Keep the fixture's settings out of the dev and prod Make configuration.
-include $(EPHEMERAL_ENV_FILE)

.PHONY: ingress
ingress:
	@printf '%s\n' '$(filter 0 1,$(HOST_INGRESS))'
