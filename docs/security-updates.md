# Daily security updates

`.github/workflows/security-updates.yml` runs every day at 4:17 AM Central (plan P14-22). GitHub may start a scheduled run late, by up to hours on a busy day, or skip one; 4:17 rather than 4:00 because the start of the hour is when that's most likely. It checks both images for security fixes and rebuilds the ones that have a fix.

## What it checks

| Branch | Image | Checked with |
|---|---|---|
| `main` | `ghcr.io/woosarr/woosarr:latest` | Trivy (image), pip-audit, npm audit |
| `develop` | `ghcr.io/woosarr/woosarr:develop` | the same |

A fix counts when:
- the image has a **HIGH or CRITICAL** vulnerability that a fresh build fixes (a newer base image or Debian packages), or
- pip-audit flags a Python package (any severity), or
- npm audit flags a web UI package at **moderate or higher**.

These are the same levels CI fails on. A fix only counts if a fresh test build actually loses the finding, so an advisory without a released fix never starts a rebuild.

## What it does

**`main`:** a patch release that contains only the security fixes. For example, after 1.2.2:

1. A pull request into `main` (branch `security/v1.2.3`) with:
   - the raised Python pins, if any;
   - `npm audit fix`, if needed;
   - the version 1.2.3;
   - a CHANGELOG section listing the fixes;
   - the Unraid listing.
2. When CI passes, it's merged (a merge commit) and tagged `v1.2.3`. That publishes `1.2.3`, `1.2` and `latest`, and copies them to Docker Hub.
3. A GitHub release, *WooSarr 1.2.3*.

It never makes a minor or major release, and never merges `develop` into `main`.

**`develop`:**
- **After a release:** `main` is merged back into `develop`, so `develop` contains what's released. `develop` then builds as the next version's pre-release (`1.2.4-dev.N`).
- **Fixes only `develop` needs:** they go in the same pull request, with a line under *[Unreleased]* in the CHANGELOG.
- **Fixes that need only a rebuild** (Debian packages): `develop` is rebuilt with no code change.

**Problems** open one issue, *Automatic security update needs attention*, which the next clean run closes. Problems include:
- CI fails;
- a merge conflict;
- something CI would fail on that can't be fixed automatically;
- the App below isn't set up;
- a release that merged but wasn't tagged or released. The issue names the merge commit and what's left to do. Until that release is finished, the next runs don't start a new one on top of it.

The scan installs and runs third-party packages, so it gets no secrets. The jobs that hold the App's token run only WooSarr's own scripts, git and gh. Before committing anything, they check the scan's changes: only the Python pins and the npm manifests may change, no new packages, no changed npm scripts, and every npm package must come from the npm registry.

## Setup: the GitHub App

The workflow's built-in token can't start CI or publishing with its own pushes and pull requests (GitHub prevents that). So it acts as a small GitHub App installed only on this repository. Until the App is set up, the scans still run and report what they would do.

1. Go to GitHub → profile picture → **Settings** → **Developer settings** → **GitHub Apps** → **New GitHub App**.
   - **GitHub App name:** for example `woosarr-security-updates`. It must be unique on GitHub, 34 characters or fewer.
   - **Homepage URL:** `https://github.com/WoosArr/woosarr`
   - **Webhook:** deselect **Active**.
   - **Permissions** → **Repository permissions:** **Contents** to *Read & write*, and **Pull requests** to *Read & write*. Leave everything else at *No access*.
   - **Where can this GitHub App be installed?** select **Only on this account**.
   - Click **Create GitHub App**.
2. The app's settings page shows its **Client ID**. Send it to Claude, or set it yourself. It isn't a secret.

   ```
   gh variable set SECURITY_APP_CLIENT_ID --repo WoosArr/woosarr --body "<client id>"
   ```

3. Generate a private key. Depending on GitHub's layout this is under **Credentials** → **Key pairs** → **New key**, or **Private keys** → **Generate a private key**. A `.pem` file downloads. Store it as a secret, then delete the file. Keep the key out of chats and commits.

   ```
   gh secret set SECURITY_APP_PRIVATE_KEY --repo WoosArr/woosarr < ~/Downloads/<app-name>.<date>.private-key.pem
   ```

4. **Install App** → **Install** beside your account → **Only select repositories** → choose `woosarr` → **Install**.

## Running it by hand

Once the workflow is on `main` (scheduled workflows run from the default branch), go to *Actions* → *Security updates* → *Run workflow*. **Dry run** is on by default: it scans and reports, with no pull requests, release, rebuild or issue changes. Every run, dry or not, also checks that the App can get a token with the permissions above. The *4 AM Central?* job's log says so, and a failure is reported. You can also start it from the command line:

```
gh workflow run security-updates.yml --repo WoosArr/woosarr -f dry_run=true
```

Each scan's findings are in the run's summary and in the `security-main` / `security-develop` artifacts.

## Undo

- **Undo a security release:** set the image tag to the previous version.
- **Finish a release that merged but wasn't tagged** (as 1.2.4 needed): tag `main`'s merge commit `vX.Y.Z` (an annotated tag, as the automation makes), push the tag, then create the GitHub release *WooSarr X.Y.Z* with its CHANGELOG section as the notes. The tag publishes the images. Then merge `main` into `develop` (`python3 scripts/security_updates.py merge-main --version X.Y.Z` on a branch from `develop`, and a pull request).
- **Stop the automation:** *Actions* → *Security updates* → **Disable workflow**, or delete the `SECURITY_APP_PRIVATE_KEY` secret. Without the secret it only scans.
