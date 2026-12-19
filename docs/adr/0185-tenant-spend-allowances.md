# 0185 · Tenant admins grant tenant spend allowances

Status: decided by Mi on 2026-12-19 in #230.

- Accept a tenant spend `allow` answer through the run API from a verified S3 bearer token with the string claim `"role": "tenant_admin"` in the run's tenant. Reason: the decision to increase tenant spend belongs to that tenant's admin.
- Refuse the entire resume before saving answers if the caller lacks that role. API keys and the local CLI carry no S3 role. Reason: request data and local usernames cannot establish tenant authority.
- Bind the authorized answers to the exact saved pause and recognize F8's generated question id and message in the outbox. Reason: a concurrent resume must not move the authorization to another pause, and existing pauses must obey the same rule.
- Let ordinary callers stop at a tenant limit or answer a user spend question. Reason: neither grants additional tenant spend.
