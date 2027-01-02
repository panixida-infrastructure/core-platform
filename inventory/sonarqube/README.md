# SonarQube repositories

`repositories.json` is the declarative inventory for repository integrations.
It does not register or configure GitHub Apps.

Each entry contains:

- `repository`: GitHub repository in `owner/name` format;
- `projectKey`: stable SonarQube project key;
- `projectName`: display name in SonarQube;
- `newCode`: `NUMBER_OF_DAYS` (30 days for services) or `PREVIOUS_VERSION`
  (the version cycle from `version.json` for NuGet libraries and their template).
- `useWireGuard`: optional boolean that enables provisioning the repository's
  `WIREGUARD_CONFIG`. Set it to `true` to issue a profile. The default is
  `false`.

The reconciliation workflow:

1. creates a private SonarQube project when it is missing;
2. binds it to the existing global GitHub integration;
3. assigns the `Sonar way` quality gate;
4. creates a project analysis token when required;
5. writes `SONAR_TOKEN` and `SONAR_PROJECT_KEY` to the repository;
6. publishes a separate `WIREGUARD_CONFIG` for repositories with WireGuard
   enabled, using a peer owned by the existing `/vpn-ci` account.
7. writes `SONAR_HOST_URL` once per GitHub organization with visibility for all
   repositories and removes obsolete repository-level copies.
8. reconciles the project's new-code policy and removes branch overrides so
   branches inherit that policy;
9. enables the SonarQube summary comment in GitHub pull requests.

The chart configures the server-wide default to 30 days. Inventory policies are
explicit, including for existing projects. Pull request analysis always compares
the source with its target branch; the project policy applies to branch analysis.
Target branches (including `development`) must have a successful analysis before
their pull requests are analyzed.

Library callers pass `project-version-file: version.json` to the reusable .NET
Sonar workflow. It sends the stable `.version` field as `sonar.projectVersion`.
Changing that field starts the next version cycle after a successful branch
analysis. Do not use a changing CI run number or the computed package build
version: it would move the baseline on every build. The initial versioned analysis
establishes the first real version; verify its resulting period in SonarQube.
Accepted issues stay in the overall backlog when they age out of the new-code
period. The policy changes which code contributes to the new-code Quality Gate.

Pushes to `main` reconcile added or updated entries in `repositories.json`.
Manual dispatch can reconcile a single repository or the full inventory.
Set `wireguard_only` to reconcile only repositories with `useWireGuard: true`.
Manual dispatch can also rotate analysis tokens.

The workflow starts a short-lived Job in Contabo through the existing SSH
access. With the Contabo Kubernetes context, run
`python scripts/kubernetes/configure-openbao.py --sonar-repositories` once
to grant the Job read access to its two OpenBao paths. Confirm that the existing
provisioning GitHub App and the Contabo SonarQube administrator credentials are
available there. Start with a single repository using the workflow's
`repository` input.

The Portal associates each managed peer with the GitHub repository ID. A
repeat sync keeps the same peer and secret. If the repository secret is
missing, the Job can publish the existing managed peer again. For a secret
with no matching record, the workflow warns and preserves the secret.

For a repository whose CI runner can already reach the configured SonarQube
URL, omit `useWireGuard` or set it to `false`. Use `use-wireguard: false`
in the caller's
Sonar analysis job as well. Revoking an already issued profile is a separate
operation.

Existing analysis tokens are retained. Use the workflow's `rotate_tokens`
input only when token rotation is required. Consumer workflow changes are made
through a separate pull request because test job names and dependency graphs
differ between repositories. The SonarQube job must depend on the test job to
consume its coverage report. Every image, package, release, or deployment job
that must be blocked by the Quality Gate must include the SonarQube job in its
dependency chain.

GitHub App registrations, names, permissions, installation approvals, IDs, and
private keys are managed outside Git. The workflow only reads the credential
contract from OpenBao.
