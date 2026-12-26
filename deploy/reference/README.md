# Kubernetes example

This directory describes the application processes, an internal admin
Service and a migration Job. Supply PostgreSQL, Redis, a namespace, a
Secret, a container registry and private HTTPS access to the admin.
Keep the first sign-in page private until you create an administrator.

## Prepare the manifests

1. Build the [image](../../Dockerfile) from the repository root. Publish
   it in your registry with an immutable version. Set `newName` and
   `newTag` in [kustomization.yaml](kustomization.yaml).
2. In the [ConfigMap](config.configmap.yaml), set database and Redis
   addresses, the admin hostname and the HTTPS origin. Both health probes
   use `Host: localhost` for the admin. Keep that host in `ALLOWED_HOSTS`.
3. Provision a Secret named `portal-for-slack-secrets` in the same namespace
   with `SECRET_KEY`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `REDIS_PASSWORD`,
   `SLACK_OAUTH_TOKEN` and `SLACK_APP_TOKEN`. Use your secret manager.
   See [configuration defaults](../../.env.template).

Render locally from the repository root and inspect the output.

```sh
kubectl kustomize deploy/reference
```

## Roll out in order

Apply the configuration first. Run the migration Job with the new image
and wait for it to complete **before** updating the Deployments. Kustomize
renders resources together. Your deployment process must enforce the
order and use a fresh Job for each migration run.

Use one Bolt replica with the Recreate strategy and one scheduler.
Slack connects over an outbound WebSocket. Expose only the admin to
authorized users. Verify the [health checks](../../docs/SELF_HOSTING.md#health-checks)
and a test request before inviting other teams.

[Operating Portal](../../docs/SELF_HOSTING.md) · [Back to Portal](../../README.md)
