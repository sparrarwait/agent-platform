# These resources were first created by hand on 6 Dec 2026. The import blocks
# adopt them into state on the first apply instead of creating duplicates.
# They are harmless once imported and can be deleted after that apply.

import {
  to = github_repository.this
  id = "agent-platform"
}

import {
  to = github_repository_ruleset.protect_main
  id = "agent-platform:28887447"
}

import {
  to = github_repository_dependabot_security_updates.this
  id = "agent-platform"
}
