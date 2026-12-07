# HashiCorp Vault Least-Privilege Assessment

## Objective
Restrict a token to read only `secret/demo-a` using Vault KV v2.

## Environment
- Vault version: 2.1.0
- Local development server
- In-memory storage
- KV v2 mount: `secret/`

## Original policy

```hcl
path "secret/data/*" {
  capabilities = ["read", "update"]
}
```

This policy is too broad. It permits reading, creating, and updating secrets across the entire KV v2 mount.

## Corrected policy

File: `demo-a-reader.hcl`

```hcl
path "secret/data/demo-a" {
  capabilities = ["read"]
}
```

This grants read access only to `demo-a`.

## Token creation

```bash
vault token create -policy=demo-a-reader -no-default-policy
```

The token response showed only `demo-a-reader` as its assigned policy.

## Verification results

| Test | Result |
|---|---|
| Create absent demo-a | Denied — 403 |
| Create absent demo-b | Denied — 403 |
| Read existing demo-a | Allowed |
| Read existing demo-b | Denied — 403 |
| Update existing demo-a | Denied — 403 |
| Update existing demo-b | Denied — 403 |
| List ACL policies | Denied — 403 |
| Read existing ACL policy | Denied — 403 |
| Create ACL policy | Denied — 403 |
| Update ACL policy | Denied — 403 |
| Delete ACL policy | Denied — 403 |

All ACL write attempts used valid HCL and returned authorization errors.

## KV v2 path distinction

The CLI command `vault kv get -mount=secret demo-a` accesses the API path `secret/data/demo-a`. ACL policies must use this API path, including `data/`.

## Reproduction

1. Start a fresh Vault development server.
2. Verify the KV v2 mount.
3. Install the corrected policy using root.
4. Create the restricted token.
5. Test creation denial before secrets exist.
6. Seed both secrets using root.
7. Test read and update permissions using the restricted token.
8. Create `assessment-existing` using root.
9. Test ACL administration denials using the restricted token.

Set `VAULT_TOKEN` explicitly for each phase. Never store tokens or secret values in this repository.

## Limitations

This assessment uses disposable in-memory development storage. It verifies KV v2 ACL permissions and ACL administration only. It does not configure production infrastructure, TLS, audit devices, AppRole, Raft, or high availability.
