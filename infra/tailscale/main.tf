# The whole tailnet policy file, from policy.hujson. Tailscale validates it and runs its
# "tests" section during plan, so a policy that breaks a test never applies.
resource "tailscale_acl" "policy" {
  acl = templatefile("${path.module}/policy.hujson", { admin_login = var.admin_login })

  # The first apply replaces Tailscale's default allow-all policy.
  overwrite_existing_content = true
}
