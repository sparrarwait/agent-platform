terraform {
  required_version = ">= 1.10"

  required_providers {
    github = {
      source  = "integrations/github"
      version = "~> 6.13"
    }
  }
}

# Authenticates with the GITHUB_TOKEN environment variable, for example
#   export GITHUB_TOKEN="$(gh auth token)"
# The token is never written to a file in this directory.
provider "github" {
  owner = var.owner
}
