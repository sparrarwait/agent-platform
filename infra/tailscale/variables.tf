variable "tailnet" {
  description = "Tailnet name. \"-\" means the tailnet the OAuth client belongs to, so no name goes in the repo."
  type        = string
  default     = "-"
}

variable "admin_login" {
  description = "Your own Tailscale login, as shown on the admin console's Users page. The policy tests use it to check what your devices can reach. It has no default, to keep it out of the repo."
  type        = string

  validation {
    condition     = can(regex("^[^\\s\"\\\\@]+@[^\\s\"\\\\@]+$", var.admin_login))
    error_message = "Use the full login name from the Users page, for example name@example.com."
  }
}
