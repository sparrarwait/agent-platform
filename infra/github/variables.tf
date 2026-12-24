variable "owner" {
  description = "GitHub account that owns the repository."
  type        = string
  default     = "sparrarwait"
}

variable "repository" {
  description = "Repository name."
  type        = string
  default     = "agent-platform"
}

variable "required_checks" {
  description = "CI job names that must pass before anything merges to main."
  type        = list(string)
  default = [
    "test",
    "opentofu (fmt, validate)",
    "gitleaks (full history)",
    "workflow lint (actionlint, zizmor)",
    "semgrep",
    "known flaws (packages, images)",
    "trivy (filesystem and misconfiguration)",
    "zap (our own web pages)",
    "analyse (python)",
    "analyse (actions)",
  ]
}
