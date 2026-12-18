# Publish checklist

What is checked before this repository is made public, and what is done right after. Stage 1 runs while it is
private: every ticked box below was checked on 18 Dec 2026. The boxes marked **stage 2** need the repository to be
public and were done right after the switch, in the order of the last section, also on 18 Dec 2026.

## Secrets and keys

- [x] Scan every commit on every branch, and the working tree, for keys and tokens: `make secret-scan` (gitleaks,
  pinned with its sha256 in `versions.env`). CI runs it on every pull request over the whole history, and
  `make selftest` proves that it reports a key in a new file and a key committed on another branch. 18 Dec, from a
  fresh clone: 33 commits (merges aside, about 874 KB) and the working tree (about 433 KB), no findings.
- [x] No repository credential exists or is needed: nothing reads this repository except a clone. `make up` applies
  the manifests from the local folder. The repository has no deploy keys and no Actions secrets or variables, and the
  workflow token is read-only, both in the workflow (`permissions: contents: read`) and by the repository's default.
- [x] No private key or kubeconfig anywhere in the history:
  `git log --all -p -- . ':!docs/publish-checklist.md' | grep -c 'PRIVATE KEY'` prints 0, and
  `git log --all --oneline -- .kube` prints nothing. The kind cluster's kubeconfig lives only in `./.kube`, which is
  git-ignored. (This file is left out of the search because it names the patterns.)
- [x] No cloud credentials:
  `git log --all -p -- . ':!docs/publish-checklist.md' | grep -cE 'AKIA[0-9A-Z]{16}|aws_secret_access_key'` prints 0.
  The project uses no cloud account, and CI has no credentials.
- [x] Grafana's admin password exists only in the cluster: `make up` generates it into the Secret `grafana-admin`,
  and `make grafana-password` reads it from there. No doc or recorded output shows it; dashboard viewers need no
  login.

## Personal and employer references

- [x] No employer or client name, internal host name, ticket number or account ID in any file or commit message:
  search the working tree, `git log --all -p` and `git log --all --format=%B` for each name that must not appear.
- [x] No local paths and no editor or local-notes files: `git ls-files` lists only project files, and a search of
  the files and the history for home-folder paths and drive letters finds nothing. Temporary paths in recorded output
  are shortened before the output goes into a doc.
- [x] Recorded output (`docs/baseline.md`, `docs/scenarios.md`) holds only data from the local kind cluster: pod
  names, times and measurements. The only IP addresses in the files and the history are 127.0.0.1 and 0.0.0.0.
- [x] Commit identities: `git log --all --format='%an <%ae>%n%cn <%ce>' | sort -u` shows the personal address of
  every commit so far, and GitHub's own for the two merges made on github.com. As for gitops-platform, the history
  keeps that address, which is already public there.
- [x] **stage 2** New commits use the GitHub noreply address: `user.email` is set in the clone, as in
  gitops-platform's.

## How readers run it

- [x] Nothing to configure: no repository URL, credential or cloud account. `make tools` downloads every tool into
  `./bin`, each checked against its sha256, and `make up` builds the service's image locally and loads it into kind.
- [x] The README's quick start works from a fresh clone with no tools, caches or cluster (18 Dec, at the commit that
  added the secret scan and the licence): `make tools` 55 s for the ten tools; `make up` 522 s, Grafana 211 s of it;
  `make status`: all 5 scrape targets up; Grafana's health check answers;
  `make faults ERROR_RATE=0.2 LATENCY_MS=150` applied by both pods after 17 and 18 s, and `make alerts` 2 min 48 s
  later showed all eight SLO alerts firing (the production ones early, as on any new cluster) with their four pages
  and four tickets in the alert log; `make faults` cleared them; `make down` 12 s. Then `make test`, `make lint` (10
  checks, 55 s), `make selftest` (25 of 25, 131 s), `make smoke` (14 s) and `make secret-scan` (2 s) passed.
  Docker's own image cache was not emptied, so the kind node image and the service's base image were local; the new
  node pulled the stack's images.
- [x] **stage 2** The same quick start from an anonymous HTTPS clone of the public repository, on a machine with no
  GitHub credentials: `git clone https://github.com/yashverma-cloud/slo-as-code.git`. 18 Dec, at the merge of
  pull request #3, with an empty home folder (no Git or Docker credentials) and no credential helper: `make tools`
  99 s; `make up` 377 s; `make status`: all 5 scrape targets up and every dashboard panel answered through Grafana
  (the rate panels had no data yet, 9 s after `make up`); `make faults ERROR_RATE=0.2 LATENCY_MS=150` applied by
  both pods after 4 and 8 s, and `make alerts` 3 minutes later showed all eight SLO alerts firing and the threshold
  error alert pending, with four pages and four tickets in the alert log; `make faults` cleared them; `make down`
  12 s. Docker's image cache was kept, as in the run above.

## License

- [x] `LICENSE` at the root: MIT, as gitops-platform. Nothing third-party is vendored: the images, the Helm charts,
  the tools and the Python packages are referenced by version with a digest, sha256 or hash, downloaded at run time
  and checked, each under its own license. The rule files in `rules/*-slos*.rules.yml` are Sloth's output for this
  repository's specs, committed so that a review shows the PromQL that will run.

## GitHub settings

- [x] Nothing to remove: no deploy keys, Actions secrets or variables (read through the API on 18 Dec).
- [x] **stage 2** Protect `main`: pull requests only, with the four CI checks required, for administrators too; no
  force pushes or deletions. While the repository is private on GitHub Free, the API refuses branch protection (403);
  it is enforced once the repository is public. Set on 18 Dec, as for gitops-platform: no approving review needed, so
  the owner can merge. The checks, by their job names:
  - `make lint (yamllint, pins, kubeconform, Sloth, promtool, amtool, otelcol, dashboards, unit tests)`
  - `make selftest (every check fails on a planted error)`
  - `make secret-scan (gitleaks, every commit on every branch, and the working tree)`
  - `make smoke (build the image, run it read-only, change faults at runtime, post to the alert log)`
- [x] **stage 2** Turn on secret scanning and push protection (free for public repositories).
- [x] **stage 2** Actions: require approval before workflows run for first-time contributors (already the setting
  once the repository was public). The workflow token stays read-only.

## History

- [x] Keep the history as it is, not squashed, as for gitops-platform: one pull request per step, each merged on
  GitHub, and the secret scan reads every commit of it.

## Going public, in order

1. Merge the pull request that adds this checklist; CI green on `main`.
2. Make the repository public: Settings, General, Danger Zone, Change visibility.
3. The GitHub settings above, and the noreply address for new commits.
4. The quick start from an anonymous clone; tick the stage 2 boxes in a pull request.
5. Link this repository from its case study on yashverma.cloud, in a pull request there (as for gitops-platform).
