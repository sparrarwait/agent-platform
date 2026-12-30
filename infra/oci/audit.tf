# The daily infrastructure check compares Oracle's settings with this folder (decision B296). The Mac's
# identity may look at settings and nothing more: no object, secret, database content or wallet, and no
# change. `inspect autonomous-databases` is deliberate, because `read` would hand out the wallet.
resource "oci_identity_policy" "mac_audit" {
  compartment_id = oci_identity_compartment.platform.id
  name           = "mac-looks-at-settings"
  description    = "The Mac may look at the platform's settings, to compare them with the code"
  statements = [
    for what in [
      "inspect security-lists",
      "inspect subnets",
      "inspect internet-gateways",
      "inspect instances",
      "inspect autonomous-databases",
      "inspect policies",
      "read buckets", # public access is only shown by reading the bucket. Objects are a separate type
      "read network-security-groups",
      "inspect ons-subscriptions",
    ] :
    "Allow group ${oci_identity_group.mac.name} to ${what} in compartment id ${oci_identity_compartment.platform.id}"
  ]
}

# The spend alarm and the rule that emails the owner sit in the tenancy's root (B414). Listing them
# is all this gives: nothing can be changed, and no spend or message is read.
resource "oci_identity_policy" "mac_alarms" {
  compartment_id = var.tenancy_ocid
  name           = "mac-looks-at-alarms"
  description    = "The Mac may list the spend alarm and event rules, to check they are still there"
  statements = [
    for what in [
      "inspect usage-budgets",
      "inspect cloudevents-rules",
    ] :
    "Allow group ${oci_identity_group.mac.name} to ${what} in tenancy"
  ]
}
