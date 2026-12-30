# OpenTofu State

OpenTofu state should not live only on a GitHub Actions runner.

## Local state

Local state is fine only for early experiments. In CI it is effectively disposable, because every runner starts clean. That means future plans cannot reliably know what was already imported or applied.

Local state is also awkward for collaboration: two operators can run different state copies and drift away from each other.

## Remote state

Use remote state before importing real Timeweb resources.

For this platform, production state uses the Timeweb Object Storage bucket:

```hcl
terraform {
  backend "s3" {
    bucket = "panixida-storage"
    key    = "core-platform/production.tfstate"
    region = "ru-1"

    endpoints = {
      s3 = "https://s3.twcstorage.ru"
    }

    skip_credentials_validation = true
    skip_metadata_api_check     = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    use_lockfile                = true
  }
}
```

GitHub Actions reads the S3 credentials from repository secrets:

```text
TOFU_STATE_ACCESS_KEY
TOFU_STATE_SECRET_KEY
```

The bucket itself is referenced as a `twc_s3_bucket` data source for now. It is not managed as a resource yet because the current provider docs do not document import syntax for `twc_s3_bucket`; managing the state bucket from the same state also deserves an explicit `prevent_destroy` review before we turn it into a resource.

The `Timeweb S3 Bucket` workflow enables versioning and expires noncurrent
versions one day after they become noncurrent. It also aborts multipart uploads
that are still incomplete one day after initiation. The rule covers the entire
`panixida-storage` bucket, including previous versions of the OpenTofu state.
Current objects have no age-based expiration under this rule.

Run the workflow with `reconcile-panixida-storage` as confirmation. It applies
the tracked rule through the S3 API, keeps other lifecycle rules, and verifies
versioning and lifecycle configuration after applying the change.

## DNS handoff

The `dns` target stores only DNS state in `core-platform/dns.tfstate`. Use the manual
workflows on `main` for the first transfer.

1. Plan `dns`. The runner moves the 14 Timeweb record bindings between local state
   copies and checks that all original IDs remain unchanged. Only the two
   `identity.contabo.panixida.ru` A records should be created.
2. Apply `dns` with `apply-dns`. The runner checks the preview again, seeds the DNS
   state, verifies the IDs and applies a fresh DNS plan. If interrupted, rerun
   the DNS plan and apply before releasing the old bindings.
3. Plan `production`. Expect 14 DNS records marked `forget`. Review any other
   changes before running `apply-production`. The workflow checks the destination
   IDs before dropping the bindings. The DNS inventory is now the `dns_records`
   output of `dns`.

Keep `production` and `dns` runs serialized during the handoff. Do not run
an independent local production apply or use an older branch during the transfer.
