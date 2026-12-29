#!/bin/sh
# Managed by Ansible (mac/ansible/roles/colima). Runs as root inside the containers' Linux
# machine, at each install (B297). It turns on Ubuntu's own daily security updates there.
# It prints CHANGED when it had to change something. It never restarts the machine.
set -eu
export DEBIAN_FRONTEND=noninteractive

# Finish any install that was cut off last time.
dpkg --configure -a

if [ ! -x /usr/bin/unattended-upgrade ]; then
  apt-get -o DPkg::Lock::Timeout=600 update
  apt-get -o DPkg::Lock::Timeout=600 install -y unattended-upgrades
  echo CHANGED
fi

# Write a file only when it differs.
put() {
  mkdir -p "$(dirname "$1")"
  printf '%s\n' "$2" >"$1.new"
  if cmp -s "$1.new" "$1"; then
    rm "$1.new"
  else
    mv "$1.new" "$1"
    echo CHANGED
  fi
}

# Which updates are installed is Ubuntu's own setting: its release and security pockets.
put /etc/apt/apt.conf.d/52platform 'APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
Unattended-Upgrade::Automatic-Reboot "false";'

# Around midday, when none of the Mac's daily jobs run.
put /etc/systemd/system/apt-daily.timer.d/platform.conf '[Timer]
OnCalendar=
OnCalendar=*-*-* 12:00 Europe/London
RandomizedDelaySec=0'
put /etc/systemd/system/apt-daily-upgrade.timer.d/platform.conf '[Timer]
OnCalendar=
OnCalendar=*-*-* 12:30 Europe/London
RandomizedDelaySec=0'

systemctl daemon-reload
systemctl unmask apt-daily.timer apt-daily-upgrade.timer >/dev/null 2>&1
systemctl enable apt-daily.timer apt-daily-upgrade.timer >/dev/null 2>&1
systemctl restart apt-daily.timer apt-daily-upgrade.timer
