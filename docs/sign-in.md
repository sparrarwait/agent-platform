# The one sign-in (B365)

One address for the Mac's pages, on the private network, with Face ID and then a password. Behind it is the one app
(B380): Today, the roadmap, the learning area, the digest and the email sign-off, with no second sign-in between them.
Sending an email from the app asks for the password again, and Oracle's notice waits for that press like any other (B430).
The pages at `localhost` keep their own ports and passwords for now; they close once you've checked the app.

Signing out happens after 15 minutes unused, and after 12 hours in any case. Approving an install
(B290) is a separate thing: this sign-in can't approve code.

## Switching it on, once

1. In the [Tailscale admin site](https://login.tailscale.com/admin/dns): HTTPS on. Give the Mac a
   dull name, because the name goes on a public list of certificates.
2. Apply the network rule that lets your devices reach port 443 on the Mac
   ([infra/tailscale](../infra/tailscale/README.md)). Read the plan before you agree to it.
3. Install on the Mac, as usual (`scripts/update-mac.sh`).
4. `scripts/sign-in-setup.sh`, and choose a password of 12 characters or more.
5. Install again (`scripts/update-mac.sh --again`). This starts the sign-in.
6. Point the private network at it:

   ```sh
   sudo /opt/homebrew/bin/tailscale serve --bg --https=443 http://127.0.0.1:8310
   ```

7. On the Mac, open `https://<the Mac's full name>/`, and sign in as `owner` with the password.
   Choose to register a device and add a passkey. It asks for a one-time code, which is here:

   ```sh
   sudo cat /Users/platform/data/front-door/state/code.txt
   ```

After that, "Sign in with a passkey" asks for Face ID or Touch ID, then the password. A passkey
saved to your Apple passwords works on the iPhone and iPad signed in to the same Apple account.

## Switching it off

```sh
sudo /opt/homebrew/bin/tailscale serve --https=443 off
```

Nothing else changes, and the pages at `localhost` carry on.

## What it is made of

`tailscale serve` adds the HTTPS certificate and passes each request to Envoy on `127.0.0.1:8310`.
Envoy asks [Authelia](https://www.authelia.com/) about every request, and lets nothing through if
Authelia doesn't answer. Authelia runs from `mac/front-door/`, on a network with no way out. Only a
scrypt hash of the password is kept. Its passkeys are in `/Users/platform/data/front-door/state`,
which is not backed up: after a rebuild you add the passkey again.
