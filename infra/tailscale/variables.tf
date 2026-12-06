variable "tailnet" {
  description = "Tailnet name. \"-\" means the tailnet the OAuth client belongs to, so no name goes in the repo."
  type        = string
  default     = "-"
}
