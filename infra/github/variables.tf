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
  default     = ["test", "gitleaks (full history)", "semgrep"]
}
