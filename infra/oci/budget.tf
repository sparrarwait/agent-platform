# Tripwire (carried from the earlier project): on Pay As You Go, any spend at
# all means something drifted outside Always Free. Treat an alert as an incident.
resource "oci_budget_budget" "tripwire" {
  compartment_id = var.tenancy_ocid
  display_name   = "free-tier-tripwire"
  description    = "Alerts on any spend; the platform should cost nothing"
  amount         = var.budget_usd
  reset_period   = "MONTHLY"
  target_type    = "COMPARTMENT"
  targets        = [var.tenancy_ocid]
}

resource "oci_budget_alert_rule" "actual" {
  budget_id      = oci_budget_budget.tripwire.id
  display_name   = "actual-spend"
  type           = "ACTUAL"
  threshold      = 100
  threshold_type = "PERCENTAGE"
  recipients     = var.alert_email
  message        = "Agent platform: real spend has reached the free-tier tripwire. Investigate now."
}

resource "oci_budget_alert_rule" "forecast" {
  budget_id      = oci_budget_budget.tripwire.id
  display_name   = "forecast-spend"
  type           = "FORECAST"
  threshold      = 100
  threshold_type = "PERCENTAGE"
  recipients     = var.alert_email
  message        = "Agent platform: forecast spend will cross the free-tier tripwire this month."
}
