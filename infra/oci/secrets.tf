# Runtime secrets the Mac reads from Vault (decisions B5, B61, B99, B144 and B146).
#
# OpenTofu creates the names and the access, never the values: secret values
# would end up in state. Chris creates each secret once in Cloud Shell
# (README "Secrets the Mac reads"), and rotates it there.
#
# There is deliberately no Trading 212 live secret here. It gets a name and a
# policy line only when a strategy reaches the live tier, as its own decision.
locals {
  mac_secret_names = {
    t212_demo = "t212-demo-api"       # {"api_key": "...", "api_secret": "..."} for demo.trading212.com
    anthropic = "anthropic-platform"  # Claude API key; the $5 monthly limit is set on the key at Anthropic
    telegram  = "mac-telegram-alerts" # {"token": "...", "chat_id": "..."}: the Mac's own alert bot, never the watchman's (B99)
    reporting = "reporting-db-reader" # {"host": "...", "password": "..."}: the reporting database's read-only login (B144)
    tiingo    = "tiingo-api"          # Tiingo key: daily US share prices, free plan (B146)
  }
}

# One identity for the Mac. It can only sign API requests (no console password,
# no tokens, no S3 keys), read the secret bundles named above, and add and read
# backups (B132, storage.tf).
resource "oci_identity_user" "mac" {
  compartment_id = var.tenancy_ocid
  name           = "agent-platform-mac"
  description    = "The Mac mini: reads its runtime secrets from Vault and adds backups, nothing else"

  # Identity domains refuse a user without an email address. This is your alert address with
  # "+agent-platform-mac" added, so mail still reaches you and the address stays distinct.
  email = replace(var.alert_email, "@", "+agent-platform-mac@")
}

resource "oci_identity_user_capabilities_management" "mac" {
  user_id                      = oci_identity_user.mac.id
  can_use_api_keys             = true
  can_use_auth_tokens          = false
  can_use_console_password     = false
  can_use_customer_secret_keys = false
  can_use_smtp_credentials     = false
}

resource "oci_identity_group" "mac" {
  compartment_id = var.tenancy_ocid
  name           = "agent-platform-mac"
  description    = "Holds only the Mac's identity"
}

resource "oci_identity_user_group_membership" "mac" {
  user_id  = oci_identity_user.mac.id
  group_id = oci_identity_group.mac.id
}

# The Mac generates its own key pair and only the public half comes here
# (docs/mac-setup.md). Until then there is no key and the identity can do nothing.
resource "oci_identity_api_key" "mac" {
  count     = var.mac_api_public_key == null ? 0 : 1
  user_id   = oci_identity_user.mac.id
  key_value = var.mac_api_public_key
}

resource "oci_identity_policy" "mac" {
  compartment_id = oci_identity_compartment.platform.id
  name           = "mac-reads-its-secrets"
  description    = "The Mac may read its named secrets and nothing else"
  statements = [
    for name in values(local.mac_secret_names) :
    "Allow group ${oci_identity_group.mac.name} to read secret-bundles in compartment id ${oci_identity_compartment.platform.id} where target.secret.name = '${name}'"
  ]
}
