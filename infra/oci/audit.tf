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
    ] :
    "Allow group ${oci_identity_group.mac.name} to ${what} in compartment id ${oci_identity_compartment.platform.id}"
  ]
}
