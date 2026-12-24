# The repository itself and its security features (decisions B14, B20, B23).
#
# Trivy exceptions, each a deliberate decision:
# - GIT-0001 (repository is public): public by decision B14, for free code and
#   secret scanning; the hygiene tests keep secrets and identifiers out.
# - GIT-0003 (vulnerability alerts): enabled by the separate
#   github_repository_vulnerability_alerts resource below, because the
#   provider has deprecated the attribute Trivy looks for.
#trivy:ignore:GIT-0001
#trivy:ignore:GIT-0003
resource "github_repository" "this" {
  name        = var.repository
  description = "Multi-agent learning platform: base infrastructure (Mac mini + OCI)"
  visibility  = "public"

  has_issues      = true
  has_projects    = false
  has_wiki        = false
  has_discussions = false

  # One merge style keeps history linear and readable.
  allow_squash_merge     = true
  allow_merge_commit     = false
  allow_rebase_merge     = false
  delete_branch_on_merge = true

  security_and_analysis {
    secret_scanning {
      status = "enabled"
    }
    secret_scanning_push_protection {
      status = "enabled"
    }
  }

  # Deleting the repo by accident would lose the decision log and history.
  lifecycle {
    prevent_destroy = true
  }
}

resource "github_repository_vulnerability_alerts" "this" {
  repository = github_repository.this.name
  enabled    = true
}

resource "github_repository_dependabot_security_updates" "this" {
  repository = github_repository.this.name
  enabled    = true

  depends_on = [github_repository_vulnerability_alerts.this]
}

# Protects main: no deletion, no force pushes, changes only by pull request
# with the required checks green. Nobody can bypass it, including the owner.
resource "github_repository_ruleset" "protect_main" {
  name        = "protect-main"
  repository  = github_repository.this.name
  target      = "branch"
  enforcement = "active"

  conditions {
    ref_name {
      include = ["~DEFAULT_BRANCH"]
      exclude = []
    }
  }

  rules {
    deletion         = true
    non_fast_forward = true

    pull_request {
      required_approving_review_count = 0
    }

    required_status_checks {
      strict_required_status_checks_policy = false

      dynamic "required_check" {
        for_each = var.required_checks
        content {
          context        = required_check.value
          integration_id = local.github_actions_app_id
        }
      }
    }

    # CodeQL's own job passes whatever it finds, so this is what stops a merge (B246).
    required_code_scanning {
      required_code_scanning_tool {
        tool                      = "CodeQL"
        alerts_threshold          = "errors"
        security_alerts_threshold = "medium_or_higher"
      }
    }
  }
}

locals {
  # The GitHub Actions app, so a check with the same name from any other app
  # cannot satisfy the rule.
  github_actions_app_id = 15368
}
