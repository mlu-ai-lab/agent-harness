**Secret store**:
What a secret manager is to the credentials broker (S4): something that reads a secret by path. The broker turns a credentials handle and a secret name into the path with its template (`{kind}`, `{id}`, `{name}` from a ref like `user:42`).
_Avoid_: vault, credential store (the run never holds one)
