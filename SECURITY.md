# Security policy

Report security problems to the [fork maintainers in private](https://github.com/tw4dl/monarch-cli/security/advisories/new).
Include the version, platform, impact and steps using synthetic data.
Use [Issues](https://github.com/tw4dl/monarch-cli/issues) for ordinary bugs.
Never attach tokens, passwords, account details, receipts, local archives or raw logs.

We review reports against main and the 0.3 beta series. This unofficial client
uses a community API that can change without notice.

Use the OS keyring where possible. File storage contains a plaintext token.
Protect password files and remove them after login. Legacy pickle files are
ignored. Log in again if you relied on one.

Treat duplicate scan checkpoints, bulk deletion archives and exported reports
as private financial data. Store them outside shared or synced folders.
Agent hooks are opt-in and can read account counts and local session metadata.
Review their scope in the README before enabling them.
