# Oracle emails the owner when something changes that the platform's own checks would see late or
# not at all (decision B305). Oracle sends it, so it arrives with the Mac off. Events costs nothing
# and the first 1,000 emails a month are free.
resource "oci_ons_notification_topic" "alerts" {
  compartment_id = oci_identity_compartment.platform.id
  name           = "platform-alerts"
  description    = "Changes worth an email"
}

# Oracle sends a confirmation email first. Nothing arrives until its link is clicked.
resource "oci_ons_subscription" "owner" {
  compartment_id = oci_identity_compartment.platform.id
  topic_id       = oci_ons_notification_topic.alerts.id
  protocol       = "EMAIL"
  endpoint       = var.alert_email
}

locals {
  # Users, groups and permissions live in the tenancy's root, not in our compartment.
  identity_events = [
    for what in [
      "createuser", "updateuser", "updateusercapabilities", "updateuserstate", "deleteuser",
      "addusertogroup", "removeuserfromgroup", "creategroup", "updategroup", "deletegroup",
      "createpolicy", "updatepolicy", "deletepolicy",
      "createidentityprovider", "updateidentityprovider", "deleteidentityprovider",
    ] : "com.oraclecloud.identitycontrolplane.${what}"
  ]

  # Oracle's own documents write these both ways, and a name that doesn't match is silent.
  credential_events = flatten([
    for what in [
      "UploadApiKey", "DeleteApiKey", "CreateAuthToken", "CreateCustomerSecretKey",
      "CreateDynamicGroup", "UpdateDynamicGroup", "AddUserToGroup", "RemoveUserFromGroup",
      ] : [
      "com.oraclecloud.identityControlPlane.${what}",
      "com.oraclecloud.identitycontrolplane.${lower(what)}",
    ]
  ])

  watched_events = distinct(concat(local.identity_events, local.credential_events, [
    # A free database warns 48 hours before Oracle stops or deletes it.
    "com.oraclecloud.databaseservice.freeautonomousdatabasestopreminder",
    "com.oraclecloud.databaseservice.freeautonomousdatabasestopped",
    "com.oraclecloud.databaseservice.freeautonomousdatabaseterminationreminder",
    "com.oraclecloud.databaseservice.freeautonomousdatabaseterminated",
    "com.oraclecloud.databaseservice.stopautonomousdatabase.end",
    "com.oraclecloud.databaseservice.deleteautonomousdatabase.end",
    "com.oraclecloud.databaseservice.updateautonomousdatabaseacl.end",
    # Failed logins, a password or wallet about to expire, an outage.
    "com.oraclecloud.databaseservice.autonomous.database.critical",
    "com.oraclecloud.objectstorage.createbucket",
    "com.oraclecloud.objectstorage.updatebucket",
    "com.oraclecloud.computeapi.schedulemaintenance",
  ]))
}

# In the root, a rule also hears every compartment below it.
resource "oci_events_rule" "alerts" {
  compartment_id = var.tenancy_ocid
  display_name   = "platform-alerts"
  description    = "Changes worth an email (B305)"
  is_enabled     = true
  condition      = jsonencode({ eventType = local.watched_events })

  actions {
    actions {
      action_type = "ONS"
      is_enabled  = true
      topic_id    = oci_ons_notification_topic.alerts.id
    }
  }
}
