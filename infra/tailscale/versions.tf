terraform {
  required_version = ">= 1.10"

  required_providers {
    tailscale = {
      source  = "tailscale/tailscale"
      version = "~> 0.29"
    }
  }
}

# Authenticates with an OAuth client from environment variables, for example
#   export TAILSCALE_OAUTH_CLIENT_ID=... TAILSCALE_OAUTH_CLIENT_SECRET=...
# using a client limited to the policy_file scope. Nothing is written to this directory.
provider "tailscale" {
  tailnet = var.tailnet
}
