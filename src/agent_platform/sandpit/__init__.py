"""The sandpit: a second, sealed copy of the agents' side of the platform, to try things in (B419).

It runs in its own small virtual machine, from Chris's own account, with the live side's own compose
files and a few lines changed (mac/sandpit/). Its root key is made up and kept in a file, the Mac is
played by one container (agent_platform.sandpit.mac), and nothing in it reaches outside.
scripts/sandpit.sh drives it; docs/sandpit.md is for the person using it.
"""
