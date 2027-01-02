# SonarQube branches and pull requests

The [Contabo deployment](../kubernetes/apps-contabo/sonarqube/server.yaml) pins the SonarQube image and verifies the matching Community Branch Plugin JAR and patched webapp with SHA256 checksums. Update the image, plugin release and both checksums together. See [deployment](deployment.md#contabo-sonarqube) for validation.

## Analysis and new code

The [repository inventory](../inventory/sonarqube/README.md) owns project policies:
30 days for services, `Previous version` for libraries. Reconciliation removes existing branch overrides.
For libraries, the reusable workflow reads the stable `.version` from
`version.json`; each successful branch analysis records that version.

PR analysis uses the PR head commit and the actual target branch, independently
of the 30-day/version window. Analyze `main` and `development` before their PRs.
The server's GitHub App needs Contents read, Pull requests read/write and Checks
read/write, and must be installed for the analyzed repository. Project bindings
enable summary comments. No App key belongs in consumer workflows.

After deployment, run the SonarQube repositories reconciliation workflow, check
`api/new_code_periods/show` globally and per project/branch, run target-branch
analysis, then PR analysis. Verify `api/project_branches/list`,
`api/project_pull_requests/list`, the PR's base branch/head SHA, the Quality Gate
check and the summary comment posted by the Sonar App.
